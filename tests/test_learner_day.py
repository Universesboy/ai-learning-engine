"""Guard: a learner's day is never taken from the server's clock by accident.

The container runs on UTC, so from 4 or 5 PM in Vancouver its date is already tomorrow. This happened twice:
a task marked done in the evening was dated tomorrow (PR #53), then an accepted AI level proposal was (the PR
that added this test). Every write that dates a record "today" takes the date the page sends, through
growth_store.learner_today; the server's day is only a fallback, and it lives in one place,
growth_store.server_day. This test fails when the server's date is read anywhere else in lengine/, so a new
record type cannot quietly start dating by UTC again.
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "lengine"
# what reads the server's calendar date: SQLite's date('now') and Python's date.today() / a UTC now cut to a day
PATTERNS = [re.compile(p) for p in (r"date\('now'\)", r"\bdate\.today\(\)", r"datetime\.now\([^)]*\)\.strftime\(\s*[\"']%Y-%m-%d[\"']\s*\)",
                                     r"datetime\.now\([^)]*\)\.date\(\)")]
# the one fallback, and column defaults of tables created by migrations (they never apply: every insert sets the date)
ALLOWED = {("growth_store.py", "server_day"), ("db.py", None)}


def _hits():
    for path in sorted(ROOT.rglob("*.py")):
        fn = None
        for no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            m = re.match(r"\s*def (\w+)", line)
            if m and not line.startswith((" " * 8,)):
                fn = m.group(1)
            if any(p.search(line) for p in PATTERNS):
                if (path.name, None) in ALLOWED or (path.name, fn) in ALLOWED:
                    continue
                yield f"{path.relative_to(ROOT.parent)}:{no} ({fn}): {line.strip()}"


def test_the_servers_date_is_read_only_in_server_day():
    found = list(_hits())
    assert not found, ("These lines read the server's (UTC) date. Take the learner's own date from the page "
                       "(growth_store.learner_today) or, as a last resort, call growth_store.server_day():\n" + "\n".join(found))
