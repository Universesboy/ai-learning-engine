"""Guards for the HTTP route table, so routes can move between modules safely.

FastAPI serves the first route that matches, and a path parameter matches any text: if
`/api/media/{book_id}` were registered before `/api/media/topics`, the topics page would be
answered by the episode route. These checks hold whatever file a route lives in:

- every route answers its own address (no earlier route takes it);
- no method + path is registered twice;
- the single-page-app fallback stays last;
- route modules use no global name they did not define or import (a route moved without its
  import would only fail when someone calls it).
"""
import ast
import builtins
import importlib
import re
from pathlib import Path

from starlette.routing import Match, Route

LENGINE = Path(__file__).resolve().parent.parent / "lengine"
PARAM = re.compile(r"\{(\w+)(?::(\w+))?\}")


def _routes(tmp_path, monkeypatch):
    monkeypatch.setenv("ENGINE_DATA", str(tmp_path))
    import lengine.api as api
    importlib.reload(api)
    return [(i, r) for i, r in enumerate(api.app.router.routes) if isinstance(r, Route)], api.app.router.routes


def _sample(path: str) -> str:
    """A concrete address for a route: numbers for parameters, two segments for `:path` ones."""
    return PARAM.sub(lambda m: "x/y" if m.group(2) == "path" else "1", path)


def _winner(routes, method: str, url: str):
    scope = {"type": "http", "method": method, "path": url, "root_path": "", "path_params": {}}
    for r in routes:
        if r.matches(scope)[0] == Match.FULL:
            return r
    return None


def test_every_route_answers_its_own_address(tmp_path, monkeypatch):
    own, every = _routes(tmp_path, monkeypatch)
    assert len(own) > 100                      # the table really loaded
    taken = []
    for _, r in own:
        for method in sorted(r.methods - {"HEAD"}):
            w = _winner(every, method, _sample(r.path))
            if w is not r:
                taken.append(f"{method} {r.path} is answered by {getattr(w, 'path', w)}")
    assert not taken, "\n".join(taken)


def test_no_route_is_registered_twice(tmp_path, monkeypatch):
    own, _ = _routes(tmp_path, monkeypatch)
    seen, twice = set(), []
    for _, r in own:
        for method in r.methods - {"HEAD"}:
            key = (method, r.path)
            if key in seen:
                twice.append(f"{method} {r.path}")
            seen.add(key)
    assert not twice, twice


def test_app_fallback_is_last(tmp_path, monkeypatch):
    own, every = _routes(tmp_path, monkeypatch)
    assert every[-1].path == "/{path:path}"    # anything registered after it could never be reached
    assert _winner(every, "GET", "/library").path == "/{path:path}"
    assert _winner(every, "GET", "/api/home").path == "/api/home"


def _route_modules():
    return [LENGINE / "api.py", *sorted((LENGINE / "routes").glob("*.py"))]


def _undefined_globals(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    defined = set(dir(builtins)) | {"__file__", "__name__"}
    for node in ast.walk(tree):                # anything bound anywhere in the file, generously
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            defined.add(node.name)
            if not isinstance(node, ast.ClassDef):
                a = node.args
                defined.update(x.arg for x in [*a.posonlyargs, *a.args, *a.kwonlyargs, a.vararg, a.kwarg] if x)
        elif isinstance(node, ast.Lambda):
            a = node.args
            defined.update(x.arg for x in [*a.posonlyargs, *a.args, *a.kwonlyargs, a.vararg, a.kwarg] if x)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            defined.update((n.asname or n.name).split(".")[0] for n in node.names)
        elif isinstance(node, ast.Name) and isinstance(node.ctx, (ast.Store, ast.Del)):
            defined.add(node.id)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            defined.add(node.name)
    used = {(n.id, n.lineno) for n in ast.walk(tree) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Load)}
    return [f"{path.name}:{line} {name}" for name, line in sorted(used, key=lambda x: x[1]) if name not in defined]


def test_route_modules_use_only_names_they_define():
    missing = [m for path in _route_modules() for m in _undefined_globals(path)]
    assert not missing, "\n".join(missing)
