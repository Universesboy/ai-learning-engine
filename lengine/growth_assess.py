"""AI 提议能力等级: the assistant reads what the learner has RECORDED for one skill and proposes a level.

It is one more assistant task ("assess"), so the budget, the same-day reuse and the run in a thread are the
assistant's. What is different is kept here:
  - the sources are the learner's own records tied to the skill (notes on linked reading reviews, results and
    finished tasks of linked projects, notes linked directly), never a self-rating; with no such record the run
    is refused before any model is called;
  - the model's proposal is checked against the same rules a manual assessment has (growth_store.assess) and
    stored in ai_suggestions as pending. It becomes an assessment only when the learner accepts it
    (source 'ai_confirmed'); a dismissed one is kept, marked.
A skill has no book or file, so its runs are filed under doc_path "skill:<id>".
"""
from __future__ import annotations

import hashlib
import json
import threading

from . import growth_store as gs
from .db import rows

PREFIX = "skill:"
TASK = ("提议能力等级", """Propose which level of ONE skill the learner's own records support. [G1] is the skill:
its definition, knowledge points, the level scale and the level recorded now. [M…] are the learner's records
tied to this skill (their notes on a reading, a project result, a finished task). Judge ONLY from the [M…]
records, never from the level recorded now or from how the learner rates themselves:
- notes on a reading show understanding at most: level 2 if they only repeat the text, 3 if they tell cases
  apart, 4 if they explain the idea in their own words. Reading alone never supports level 5 or higher.
- level 5 or higher needs a project result or a finished task with something delivered, and must cite it.
- resources marked done ([G2]) show what was studied, not what the learner can do.
In "points": what each record shows about this skill (type "inference", citing it), then what record is
missing for the next level (type "question"). In "proposal": the level (1-7), the evidence_type that fits the
cited records ("recall" notes in their own words, "case" analysis of a case, "exercise", "project",
"feedback" from a real customer or user, "review"), the [M…] ids it rests on, and one or two sentences of
reason. If the records are too thin to support any level, set "level" to null and say what is missing in
"gaps". This is a suggestion: the learner decides.""")
SHAPE = ', "proposal": {"level": 3, "evidence_type": "recall", "cites": ["M1"], "reason": "..."}'
MAX_RECORDS = 12
MAX_PRACTICE = 6               # room kept for project records, so linked readings cannot crowd them out
PER_LINK = 4
PRACTICE = ("project", "exercise", "feedback")
_decide_lock = threading.Lock()


def skill_id_of(doc_path: str | None) -> int | None:
    tail = (doc_path or "")[len(PREFIX):]
    return int(tail) if (doc_path or "").startswith(PREFIX) and tail.isdigit() else None


def _records(con, skill_id: int) -> list[dict]:
    """The learner's records tied to the skill: text, and which row it is. Project records (finished tasks,
    results) come first and keep their room; at most PER_LINK of each kind per link, newest first."""
    out: list[dict] = []
    seen: set[tuple[str, int]] = set()

    def add(kind: str, row_id: int, label: str, body: str | None, title: str | None):
        if (kind, row_id) not in seen and (body or "").strip():
            seen.add((kind, row_id))
            out.append({"text": (label + body)[:700], "title": title, "evidence_kind": kind, "evidence_id": row_id})

    def task(t: dict, project: str):
        if t["status"] == "done" and (t["deliverable"] or t["evidence"]):
            add("task", t["id"], f"（完成的任务 · {project}）", t["title"] + (f"\n交付物：{t['deliverable']}" if t["deliverable"] else "")
                + (f"\n证据：{t['evidence']}" if t["evidence"] else ""), project)

    def result(r: dict, project: str):
        value = r["value_text"] or ("" if r["value"] is None else f"{r['value']:g}")
        add("result", r["id"], f"（项目结果 · {project}）", f"{r['metric']}：{value}" + (f"\n{r['note']}" if r["note"] else ""), project)

    for l in gs.links_of(con, "skill", skill_id):
        kind, rid = l["kind"], l["ref_id"]
        if kind == "review":
            r = con.execute("SELECT source_title FROM reading_reviews WHERE id=? AND deleted_at IS NULL", (rid,)).fetchone()
            for n in rows(con.execute("SELECT id, kind, body FROM notes WHERE review_id=? AND deleted_at IS NULL AND trim(body) <> '' "
                                      "ORDER BY id DESC LIMIT ?", (rid, PER_LINK))) if r else []:
                add("note", n["id"], f"（{'读后的思考' if n['kind'] == 'reflection' else '阅读笔记'} · 《{r['source_title']}》）", n["body"],
                    r["source_title"])
        elif kind == "project":
            p = con.execute("SELECT name FROM growth_projects WHERE id=? AND deleted_at IS NULL", (rid,)).fetchone()
            if not p:
                continue
            for x in rows(con.execute("SELECT * FROM project_results WHERE project_id=? ORDER BY id DESC LIMIT ?", (rid, PER_LINK))):
                result(x, p["name"])
            for x in rows(con.execute("SELECT * FROM project_tasks WHERE project_id=? AND deleted_at IS NULL AND status='done' AND "
                                      "(trim(coalesce(deliverable,'')) <> '' OR trim(coalesce(evidence,'')) <> '') "
                                      "ORDER BY id DESC LIMIT ?", (rid, PER_LINK))):
                task(x, p["name"])
        elif kind == "note":
            n = con.execute("SELECT id, title, body FROM notes WHERE id=? AND deleted_at IS NULL", (rid,)).fetchone()
            if n:
                add("note", n["id"], f"（我的记录{' · ' + n['title'] if n['title'] else ''}）", n["body"], n["title"])
        elif kind in ("task", "result"):
            x = con.execute(f"SELECT x.*, p.name AS project FROM {'project_tasks' if kind == 'task' else 'project_results'} x "
                            "JOIN growth_projects p ON p.id=x.project_id AND p.deleted_at IS NULL WHERE x.id=?", (rid,)).fetchone()
            if x and not dict(x).get("deleted_at"):
                (task if kind == "task" else result)(dict(x), x["project"])
    practice = [r for r in out if r["evidence_kind"] in ("task", "result")][:MAX_PRACTICE]
    return (practice + [r for r in out if r["evidence_kind"] == "note"])[:MAX_RECORDS]


def gather(con, doc_path: str | None) -> dict:
    from .assistant import AssistantError
    sid = skill_id_of(doc_path)
    try:
        s = gs.skill(con, sid) if sid is not None else None
    except (KeyError, gs.GrowthDataError):
        s = None
    if not s or s.get("deleted_at"):
        raise AssistantError("没有这项能力")
    records = _records(con, sid)
    if not records:
        raise AssistantError("这项能力还没有可以依据的记录。先把一篇写过笔记的阅读复盘、一个有结果的项目或一条完成并写了交付物的任务关联到它；"
                             "没有记录时 AI 不会猜等级。")
    now = s["level"]
    scale = "；".join(f"{i} {en}（{zh}）" for i, (en, zh) in enumerate(zip(gs.LEVELS, gs.LEVEL_ZH), 1))
    src = [{"id": "G1", "title": s["name"], "text": f"能力：{s['name']}" + (f"\n定义：{s['definition']}" if s["definition"] else "")
            + ("\n知识点：" + "；".join(s["knowledge"]) if s["knowledge"] else "") + f"\n等级表：{scale}"
            + (f"\n现在记录的等级：{now['level']} {now['name']}，依据是{now['evidence_label']}（{now['assessed_on']}）" if now else "\n现在还没有评估过")}]
    done = [r["title"] for r in gs.list_resources(con) if r["skill_id"] == sid and r["status"] == "done"]
    if done:
        src.append({"id": "G2", "title": s["name"], "text": "标成已学完的资源：" + "；".join(done[:20])})
    src += [{"id": f"M{i}", **r} for i, r in enumerate(records, 1)]
    stamp = hashlib.sha1(json.dumps([[x["id"], x["text"]] for x in src], ensure_ascii=False).encode()).hexdigest()[:16]
    return {"task": "assess", "book_id": None, "doc_path": f"{PREFIX}{sid}", "title": s["name"], "quote": "", "question": "",
            "version": stamp, "sources": src, "skill_id": sid, "current": now["level"] if now else None}


def proposal(raw, g: dict) -> dict | None:
    """The model's proposal, kept only when it rests on a record and held to the rules of a manual assessment:
    the kind of evidence follows from the records cited, and a level the evidence cannot carry is lowered."""
    by_id = {s["id"]: s for s in g["sources"] if s["id"].startswith("M")}
    if not isinstance(raw, dict) or isinstance(raw.get("level"), bool) or not isinstance(raw.get("level"), int):
        return None
    raw_cites = raw.get("cites") if isinstance(raw.get("cites"), list) else []
    cites = list(dict.fromkeys(c for c in raw_cites if isinstance(c, str) and c in by_id))
    if not cites or not 1 <= raw["level"] <= 7:
        return None
    level, etype = raw["level"], raw.get("evidence_type")
    practice = next((c for c in cites if by_id[c]["evidence_kind"] in ("task", "result")), None)
    # the kind of evidence is what the cited records are, whatever the model called it: practice only with a
    # project's own record (a finished task or a result) behind it, and such a record is never mere recall
    if practice:
        etype = etype if etype in PRACTICE else "project"
    else:
        etype = etype if etype in ("recall", "case", "review") else "recall"
    asked = level
    if level >= 5 and etype not in PRACTICE:
        level = 4
    rec = by_id[practice or cites[0]]
    return {"skill_id": g["skill_id"], "level": level, "asked": asked, "evidence_type": etype, "evidence_kind": rec["evidence_kind"],
            "evidence_id": rec["evidence_id"], "cites": cites, "reason": str(raw.get("reason") or "").strip()[:500],
            "current": g.get("current"), "level_name": gs.LEVELS[level - 1], "level_zh": gs.LEVEL_ZH[level - 1],
            "evidence_label": gs.EVIDENCE[etype]}


def record(con, out_id: int, p: dict) -> int:
    """Files the proposal as a pending suggestion (no commit: it goes in with the run's result)."""
    return con.execute("INSERT INTO ai_suggestions(ai_output_id, kind, payload, reason) VALUES (?, 'assessment', ?, ?)",
                       (out_id, json.dumps({k: p[k] for k in ("skill_id", "level", "evidence_type", "evidence_kind", "evidence_id")},
                                           ensure_ascii=False), p["reason"] or None)).lastrowid


def state(con, out_id: int) -> dict | None:
    """Where the proposal of a run stands: pending, accepted (with the level the learner recorded) or dismissed."""
    r = con.execute("SELECT s.id, s.status, s.decided_at, a.level FROM ai_suggestions s LEFT JOIN skill_assessments a "
                    "ON s.result_kind='assessment' AND a.id=s.result_id WHERE s.ai_output_id=? AND s.kind='assessment' "
                    "ORDER BY s.id DESC LIMIT 1", (out_id,)).fetchone()
    return dict(r) if r else None


def decide(con, suggestion_id: int, action: str, level: int | None = None, today: str | None = None) -> dict:
    """The learner's answer. Accepting records a new assessment (their own level if they changed it), under the
    same rules as one entered by hand, dated today as the learner's device sees it (the page sends its date: the
    server's UTC day is already tomorrow in a Vancouver evening); nothing is written to the skill otherwise."""
    if action not in ("accept", "dismiss"):
        raise gs.GrowthDataError("只能采纳或不采纳")
    s = con.execute("SELECT * FROM ai_suggestions WHERE id=? AND kind='assessment'", (suggestion_id,)).fetchone()
    if not s:
        raise gs.GrowthDataError("没有这条提议")
    if s["status"] != "pending":
        raise gs.GrowthDataError("这条提议已经处理过了")
    p = json.loads(s["payload"])
    day = gs.learner_today(today, "评估日期") if action == "accept" else ""
    with _decide_lock:   # one answer at a time: two presses cannot both find it pending
        return _decide(con, s, p, action, level, day)


def _decide(con, s, p: dict, action: str, level: int | None, day: str) -> dict:
    suggestion_id = s["id"]
    if con.execute("SELECT status FROM ai_suggestions WHERE id=?", (suggestion_id,)).fetchone()[0] != "pending":
        raise gs.GrowthDataError("这条提议已经处理过了")
    try:
        if action == "dismiss":
            con.execute("UPDATE ai_suggestions SET status='dismissed', decided_at=datetime('now') WHERE id=?", (suggestion_id,))
            con.commit()
            return {"status": "dismissed"}
        mine = p["level"] if level is None else level
        note = ("（AI 提议，我确认）" if mine == p["level"] else f"（AI 提议第 {p['level']} 级，我改成第 {mine} 级）") + (s["reason"] or "")
        a = gs.assess(con, p["skill_id"], mine, p["evidence_type"], evidence_kind=p["evidence_kind"], evidence_id=p["evidence_id"],
                      note=note, source="ai_confirmed", assessed_on=day, commit=False)
        con.execute("UPDATE ai_suggestions SET status='accepted', result_kind='assessment', result_id=?, decided_at=datetime('now') "
                    "WHERE id=?", (a["id"], suggestion_id))
        con.commit()
        return {"status": "accepted", "assessment": a}
    except Exception:
        con.rollback()
        raise
