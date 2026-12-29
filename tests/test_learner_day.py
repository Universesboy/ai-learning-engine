"""Guard: a learner's day is never taken from the server's clock by accident.

The container runs on UTC, so from 4 or 5 PM in Vancouver its date is already tomorrow. This happened twice:
a task marked done in the evening was dated tomorrow (PR #53), then an accepted AI level proposal was (the PR
that added this test). A third time it was the zone, not the date: 今日复习 cut days with `.astimezone()`, the
server's zone, so its daily limit started over at 4 PM and a record answered at 3 PM and 5 PM was scheduled twice;
that zone now comes from the page too (lengine/clock.py), and a bare `.astimezone()` is caught here as well. Every write that dates a record "today" takes the date the page sends, through
growth_store.learner_today; the server's day is only a fallback, and it lives in one place,
growth_store.server_day. This test fails when the server's date is read anywhere else in lengine/, so a new
record type cannot quietly start dating by UTC again.

What it cannot see: a full timestamp kept in a variable and cut to a day later (now.strftime("%Y-%m-%d") two
lines after now = datetime.now(...)). Timestamps are fine to store; cutting one to a calendar day is the step
to route through learner_today.
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "lengine"
# what reads the server's calendar date: SQLite's date('now'…) / CURRENT_DATE, and in Python date.today(),
# utcnow(), or a now() cut straight to a day
PATTERNS = [re.compile(p, re.I) for p in (
    r"\bdate\(\s*['\"]now['\"]", r"\bcurrent_date\b", r"\bdate\.today\(\)", r"\butcnow\(\)",
    r"\.now\([^)]*\)\s*\.\s*(?:date\(\)|strftime\(\s*['\"]%Y-%m-%d['\"]\s*\))",
    r"\.astimezone\(\s*\)")]   # the server's own zone: a local day cut with it ends at 4 PM in Vancouver
# the one fallback, and column defaults of tables created by migrations (they never apply: every insert sets the date)
ALLOWED = {("growth_store.py", "server_day"), ("clock.py", "learner_zone"), ("db.py", None)}


def _functions(tree: ast.AST) -> list[tuple[int, int, str]]:
    return [(n.lineno, n.end_lineno, n.name) for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]


def _hits():
    for path in sorted(ROOT.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        funcs = _functions(ast.parse(text))
        for no, line in enumerate(text.splitlines(), 1):
            if not any(p.search(line) for p in PATTERNS):
                continue
            inner = min((f for f in funcs if f[0] <= no <= f[1]), key=lambda f: f[1] - f[0], default=None)
            fn = inner[2] if inner else None
            if (path.name, None) in ALLOWED or (path.name, fn) in ALLOWED:
                continue
            yield f"{path.relative_to(ROOT.parent)}:{no} ({fn or 'module level'}): {line.strip()}"


def test_the_servers_date_is_read_only_in_server_day():
    found = list(_hits())
    assert not found, ("These lines read the server's (UTC) date. Take the learner's own date from the page "
                       "(growth_store.learner_today) or, as a last resort, call growth_store.server_day(); for a local time of day "
                       "use clock.local(dt):\n" + "\n".join(found))


def test_the_guard_sees_the_usual_spellings(tmp_path):
    """The patterns catch the ways this codebase (and SQLite) spell \"today\"."""
    for line in ("coalesce(?, date('now'))", 'DATE("now", "localtime")', "WHERE d = CURRENT_DATE", "date.today()",
                 "datetime.utcnow().date()", "datetime.now(timezone.utc).strftime('%Y-%m-%d')", "datetime.now().date()",
                 "now.astimezone().date()", "local = now.astimezone( )"):
        assert any(p.search(line) for p in PATTERNS), line
    for line in ("datetime('now')", "datetime.now(timezone.utc)", "date.fromisoformat(s)", "dt.astimezone(timezone.utc)",
                 "clock.local(now)"):   # timestamps are fine
        assert not any(p.search(line) for p in PATTERNS), line
