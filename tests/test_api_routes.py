"""Guards for the HTTP route table, so routes can move between modules safely.

FastAPI serves the first route that matches, and a path parameter matches any text: if
`/api/media/{book_id}` were registered before `/api/media/topics`, the topics page would be
answered by the episode route. These checks hold whatever file a route lives in:

- every route answers its own address (no earlier route takes it);
- no method + path is registered twice;
- every route written in the source is in the table (a module nobody included would lose its routes
  silently, because the single-page-app fallback answers every unknown GET with a page);
- the single-page-app fallback stays last;
- route modules use no global name they did not define or import (a route moved without its
  import would only fail when someone calls it).

Routes are found through `matches()` and `original_router`, so the checks see routes added with
`include_router` both on FastAPI versions that copy them into the app and on versions that keep the
included router as one entry. If a future version hides them some other way, the count check fails.
"""
import ast
import builtins
import importlib
import re
import symtable
from pathlib import Path

from starlette.routing import Match

LENGINE = Path(__file__).resolve().parent.parent / "lengine"
PARAM = re.compile(r"\{(\w+)(?::(\w+))?\}")
HTTP = {"get", "post", "put", "patch", "delete", "api_route"}


def _table(tmp_path, monkeypatch):
    monkeypatch.setenv("ENGINE_DATA", str(tmp_path))
    import lengine.api as api
    importlib.reload(api)
    return api.app.router.routes


def _flat(routes):
    """Our own routes in the order they are tried, looking inside included routers."""
    for r in routes:
        inner = getattr(r, "original_router", None)
        if inner is not None:
            assert not r.include_context.prefix, "route modules write full paths, so they stay searchable"
            yield from _flat(inner.routes)
        elif getattr(getattr(r, "endpoint", None), "__module__", "").startswith("lengine"):
            yield r


def _sample(path: str) -> str:
    """A concrete address for a route: numbers for parameters, two segments for `:path` ones."""
    return PARAM.sub(lambda m: "x/y" if m.group(2) == "path" else "1", path)


def _winner(routes, method: str, url: str):
    """The function that answers this request: the first full match, as the server picks it."""
    scope = {"type": "http", "method": method, "path": url, "root_path": "", "path_params": {}}
    for r in routes:
        match, child = r.matches(scope)
        if match != Match.FULL:
            continue
        if "endpoint" in child:
            return child["endpoint"]
        inner = getattr(r, "original_router", None)
        if inner is None:
            return r                           # a mount (built assets)
        if (found := _winner(inner.routes, method, url)) is not None:
            return found
    return None


def _route_modules():
    return [LENGINE / "api.py", *sorted((LENGINE / "routes").glob("*.py"))]


def _written_routes() -> int:
    """How many `@app.get(...)` / `@router.post(...)` lines the source has."""
    n = 0
    for path in _route_modules():
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                n += sum(isinstance(d, ast.Call) and isinstance(d.func, ast.Attribute) and d.func.attr in HTTP
                         and isinstance(d.func.value, ast.Name)      # whatever the router is called
                         for d in node.decorator_list)
    return n


def test_every_written_route_is_served(tmp_path, monkeypatch):
    own = list(_flat(_table(tmp_path, monkeypatch)))
    assert len(own) == _written_routes() > 100


def test_every_route_answers_its_own_address(tmp_path, monkeypatch):
    every = _table(tmp_path, monkeypatch)
    taken = []
    for r in _flat(every):
        for method in sorted(r.methods - {"HEAD"}):
            w = _winner(every, method, _sample(r.path))
            if w is not r.endpoint:
                taken.append(f"{method} {r.path} is answered by {getattr(w, '__name__', w)}")
    assert not taken, "\n".join(taken)


def test_no_route_is_registered_twice(tmp_path, monkeypatch):
    seen, twice = set(), []
    for r in _flat(_table(tmp_path, monkeypatch)):
        for method in r.methods - {"HEAD"}:
            key = (method, r.path)
            if key in seen:
                twice.append(f"{method} {r.path}")
            seen.add(key)
    assert not twice, twice


def test_app_fallback_is_last(tmp_path, monkeypatch):
    every = _table(tmp_path, monkeypatch)
    import lengine.api as api
    assert every[-1].path == "/{path:path}"    # anything registered after it could never be reached
    assert _winner(every, "GET", "/library") is every[-1].endpoint
    assert _winner(every, "GET", "/api/home") is api.home


def _undefined_globals(path: Path) -> list[str]:
    """Names a function reads from the module that the module never binds at its top level."""
    src = path.read_text(encoding="utf-8")
    top = symtable.symtable(src, str(path), "exec")
    bound = {s.get_name() for s in top.get_symbols() if s.is_assigned() or s.is_imported()}
    bound |= set(dir(builtins)) | {"__file__", "__name__"}
    missing = set()

    def walk(table):
        for s in table.get_symbols():
            reads_module = s.is_global() if table is not top else not (s.is_assigned() or s.is_imported())
            if s.is_referenced() and reads_module and s.get_name() not in bound:
                missing.add(s.get_name())
        for child in table.get_children():
            walk(child)

    walk(top)
    tree = ast.parse(src)
    # `from __future__ import annotations` keeps annotations as text, so the pass above does not see
    # them; FastAPI and pydantic still look them up in the module when the app loads or a route runs.
    for node in ast.walk(tree):
        notes = []
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            a = node.args
            notes = [x.annotation for x in [*a.posonlyargs, *a.args, *a.kwonlyargs, a.vararg, a.kwarg] if x]
            notes.append(node.returns)
        elif isinstance(node, ast.ClassDef):
            notes = [x.annotation for x in node.body if isinstance(x, ast.AnnAssign)]
        for note in filter(None, notes):
            missing |= {n.id for n in ast.walk(note) if isinstance(n, ast.Name) and n.id not in bound}
    lines = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id in missing:
            lines[node.id] = min(node.lineno, lines.get(node.id, node.lineno))
    return [f"{path.name}:{lines.get(name, '?')} {name}" for name in sorted(missing)]


def test_route_modules_use_only_names_they_define():
    missing = [m for path in _route_modules() for m in _undefined_globals(path)]
    assert not missing, "\n".join(missing)
