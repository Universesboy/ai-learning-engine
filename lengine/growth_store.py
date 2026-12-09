"""个人成长 data: goals, skills and their assessments, practical projects, reading reviews, and the links between
them (migration 14).

Rules every function here keeps:
- The learner's words live in notes (versioned, never hard deleted); this module only points at them.
- Goals, skills, projects, tasks and reviews are archived or soft deleted, never removed; every field edit writes
  its old and new value to growth_changes, so a goal's history can be shown.
- A skill's level is the latest confirmed assessment. Reading something never changes it: only
  assess() does, and it needs a kind of evidence.
- A project's progress counts only tasks that are done AND name a deliverable; with no tasks it has none.
- Relations go through the shared links table; unlinking soft deletes the link row.
"""
from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from datetime import date, datetime, timezone
from pathlib import Path

from . import ingest
from .db import j, rows

LEVELS = ["Unfamiliar", "Learning", "Understands", "Can Explain", "Can Apply", "Can Teach", "Mastered"]
LEVEL_ZH = ["没接触过", "在学", "能判断例子", "能讲清", "用过一次", "能教别人", "熟练掌握"]
EVIDENCE = {"self": "自评", "recall": "主动回忆", "case": "案例分析", "exercise": "练习", "project": "项目实践",
            "feedback": "真实反馈", "review": "复测"}
HORIZONS = {"short": "近期（30–90 天）", "mid": "中期（3–12 个月）", "long": "长期（1–5 年）"}
STATUSES = ("planned", "active", "paused", "done")
FOCUS = ("active", "next", "candidate", "paused")
TASK_STATUSES = ("todo", "doing", "done")
NOTE_KINDS = ("note", "reflection", "journal", "weekly")
TIERS = {"essential": "必读", "deep": "深入", "practical": "练习", "case": "案例", "reference": "速查"}
RESOURCE_STATUSES = ("todo", "doing", "done")
# what links may tie together in 个人成长 (the links table also holds annotation/note/concept/book links)
LINK_KINDS = ("goal", "skill", "project", "review", "book", "note", "annotation", "concept", "task", "result")
LINK_TYPES = ("related", "requires", "supports", "practices", "evidence", "agrees", "differs", "extends")
MAX_TEXT = 20000


class GrowthDataError(ValueError):
    """A rejected write; the message is shown to the learner as is."""


# ---- shared helpers -------------------------------------------------------------------------------------
def _clean(value, field: str, required: bool = False, limit: int = MAX_TEXT) -> str | None:
    if value is None:
        if required:
            raise GrowthDataError(f"{field}不能是空的")
        return None
    value = str(value).strip()
    if required and not value:
        raise GrowthDataError(f"{field}不能是空的")
    if len(value) > limit:
        raise GrowthDataError(f"{field}最多 {limit} 字")
    return value or None


def _int(value, field: str, allow_none: bool = False) -> int | None:
    if value is None or value == "":
        if allow_none:
            return None
        return 0
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        raise GrowthDataError(f"{field}要是整数")
    try:
        n = int(value)
    except ValueError:
        raise GrowthDataError(f"{field}要是整数")
    if abs(n) >= 2 ** 63:
        raise GrowthDataError(f"{field}太大了")
    return n


def _date(value, field: str) -> str | None:
    if value in (None, ""):
        return None
    try:
        return date.fromisoformat(str(value)[:10]).isoformat()
    except ValueError:
        raise GrowthDataError(f"{field}要写成 2027-03-01 这样的日期")


def _one(con, table: str, row_id: int) -> dict:
    r = con.execute(f"SELECT * FROM {table} WHERE id=?", (row_id,)).fetchone()
    if not r:
        raise KeyError(row_id)
    return dict(r)


def _log(con, entity: str, entity_id: int, action: str, field: str | None = None, old=None, new=None) -> None:
    con.execute("INSERT INTO growth_changes(entity, entity_id, action, field, old, new) VALUES (?,?,?,?,?,?)",
                (entity, entity_id, action, field, None if old is None else str(old), None if new is None else str(new)))


def _update(con, table: str, entity: str, row_id: int, changes: dict) -> dict:
    """Writes only fields that really change, logging each; a soft-deleted row cannot be edited."""
    old = _one(con, table, row_id)
    if old.get("deleted_at"):
        raise GrowthDataError("已删除的记录不能修改，先恢复")
    diff = {k: v for k, v in changes.items() if old.get(k) != v}
    if diff:
        sets = ", ".join(f"{k}=?" for k in diff)
        con.execute(f"UPDATE {table} SET {sets}, updated_at=datetime('now') WHERE id=?", (*diff.values(), row_id))
        for k, v in diff.items():
            _log(con, entity, row_id, "update", k, old.get(k), v)
        con.commit()
    return _one(con, table, row_id)


def _set_flag(con, table: str, entity: str, row_id: int, column: str, on: bool) -> dict:
    old = _one(con, table, row_id)
    if bool(old[column]) == on:
        return old
    value = "datetime('now')" if on else "NULL"
    try:
        con.execute(f"UPDATE {table} SET {column}={value}, updated_at=datetime('now') WHERE id=?", (row_id,))
    except sqlite3.IntegrityError:  # restoring a skill whose name was given to a new one meanwhile (nothing was changed)
        raise GrowthDataError("同一级下已经有这个名字的能力了，先改掉其中一个的名字")
    _log(con, entity, row_id, {"archived_at": ("archive", "unarchive"), "deleted_at": ("delete", "restore")}[column][0 if on else 1])
    con.commit()
    return _one(con, table, row_id)


def history(con, entity: str, row_id: int) -> list[dict]:
    return rows(con.execute("SELECT action, field, old, new, created_at FROM growth_changes "
                            "WHERE entity=? AND entity_id=? ORDER BY id", (entity, row_id)))


def _exists(con, kind: str, row_id: int) -> bool:
    table = {"goal": "growth_goals", "skill": "growth_skills", "project": "growth_projects",
             "review": "reading_reviews", "book": "books", "note": "notes", "annotation": "annotations",
             "concept": "concepts", "task": "project_tasks", "result": "project_results"}[kind]
    live = " AND deleted_at IS NULL" if table not in ("books", "concepts", "project_results") else ""
    return bool(con.execute(f"SELECT 1 FROM {table} WHERE id=?{live}", (row_id,)).fetchone())


# ---- links -----------------------------------------------------------------------------------------------
def link(con, a_kind: str, a_id: int, b_kind: str, b_id: int, type: str = "related", note: str | None = None,
         origin: str = "user", commit: bool = True) -> dict:
    """Ties two records; linking the same pair again (or one that was unlinked) restores the one row."""
    if a_kind not in LINK_KINDS or b_kind not in LINK_KINDS:
        raise GrowthDataError("不能关联这种记录")
    if type not in LINK_TYPES:
        raise GrowthDataError(f"关联类型只能是 {LINK_TYPES}")
    if (a_kind, a_id) == (b_kind, b_id):
        raise GrowthDataError("不能关联自己")
    for k, i in ((a_kind, a_id), (b_kind, b_id)):
        if not _exists(con, k, i):
            raise GrowthDataError(f"找不到要关联的记录（{k} {i}）")
    if a_kind == b_kind == "skill" and type == "requires" and _requires_path(con, b_id, a_id):
        raise GrowthDataError("这样会形成循环依赖")
    con.execute("INSERT INTO links(a_kind, a_id, b_kind, b_id, type, origin, note) VALUES (?,?,?,?,?,?,?) "
                "ON CONFLICT(a_kind, a_id, b_kind, b_id, type) DO UPDATE SET deleted_at=NULL, note=coalesce(excluded.note, note)",
                (a_kind, a_id, b_kind, b_id, type, origin, note))
    if commit:
        con.commit()
    return dict(con.execute("SELECT * FROM links WHERE a_kind=? AND a_id=? AND b_kind=? AND b_id=? AND type=?",
                            (a_kind, a_id, b_kind, b_id, type)).fetchone())


def _requires_path(con, start: int, target: int) -> bool:
    """Whether skill start already (transitively) requires skill target."""
    seen, todo = set(), [start]
    while todo:
        cur = todo.pop()
        if cur == target:
            return True
        if cur in seen:
            continue
        seen.add(cur)
        todo += [r["b_id"] for r in con.execute("SELECT b_id FROM links WHERE a_kind='skill' AND a_id=? AND b_kind='skill' "
                                                "AND type='requires' AND deleted_at IS NULL", (cur,))]
    return False


def unlink(con, link_id: int) -> None:
    if not con.execute("UPDATE links SET deleted_at=datetime('now') WHERE id=? AND deleted_at IS NULL", (link_id,)).rowcount:
        raise KeyError(link_id)
    con.commit()


def links_of(con, kind: str, row_id: int) -> list[dict]:
    """Live links touching a record, each with the other side's kind, id and title."""
    out = []
    for r in rows(con.execute("SELECT * FROM links WHERE deleted_at IS NULL AND ((a_kind=? AND a_id=?) OR (b_kind=? AND b_id=?)) "
                              "ORDER BY id", (kind, row_id, kind, row_id))):
        mine = (r["a_kind"], r["a_id"]) == (kind, row_id)
        other_kind, other_id = (r["b_kind"], r["b_id"]) if mine else (r["a_kind"], r["a_id"])
        if other_kind not in LINK_KINDS:
            continue
        out.append({"id": r["id"], "type": r["type"], "direction": "out" if mine else "in", "origin": r["origin"],
                    "note": r["note"], "kind": other_kind, "ref_id": other_id, "title": _title(con, other_kind, other_id)})
    return out


def _title(con, kind: str, row_id: int) -> str | None:
    sql = {"goal": "SELECT title FROM growth_goals WHERE id=?", "skill": "SELECT name FROM growth_skills WHERE id=?",
           "project": "SELECT name FROM growth_projects WHERE id=?", "review": "SELECT source_title FROM reading_reviews WHERE id=?",
           "book": "SELECT title FROM books WHERE id=?", "note": "SELECT coalesce(title, substr(body,1,40)) FROM notes WHERE id=?",
           "annotation": "SELECT substr(coalesce(nullif(quote,''),''),1,40) FROM annotations WHERE id=?",
           "concept": "SELECT name FROM concepts WHERE id=?", "task": "SELECT title FROM project_tasks WHERE id=?",
           "result": "SELECT metric FROM project_results WHERE id=?"}[kind]
    r = con.execute(sql, (row_id,)).fetchone()
    return r[0] if r else None


# ---- goals -----------------------------------------------------------------------------------------------
def _goal_fields(data: dict, partial: bool) -> dict:
    out = {}
    if "horizon" in data or not partial:
        if data.get("horizon") not in HORIZONS:
            raise GrowthDataError("目标期限只能是 short / mid / long")
        out["horizon"] = data["horizon"]
    if "title" in data or not partial:
        out["title"] = _clean(data.get("title"), "目标名称", required=True, limit=200)
    for k, label in (("description", "描述"), ("why", "为什么重要"), ("done_criteria", "完成标准")):
        if k in data:
            out[k] = _clean(data[k], label)
    if "status" in data:
        if data["status"] not in STATUSES:
            raise GrowthDataError(f"状态只能是 {STATUSES}")
        out["status"] = data["status"]
    if "priority" in data:
        out["priority"] = _int(data["priority"], "优先级")
    for k, label in (("start_on", "开始日期"), ("due_on", "截止日期")):
        if k in data:
            out[k] = _date(data[k], label)
    if "parent_id" in data:
        out["parent_id"] = _int(data["parent_id"], "上级", allow_none=True)
    return out


def _check_parent(con, table: str, row_id: int | None, parent_id: int | None) -> None:
    if parent_id is None:
        return
    if not con.execute(f"SELECT 1 FROM {table} WHERE id=? AND deleted_at IS NULL", (parent_id,)).fetchone():
        raise GrowthDataError("上级不存在")
    cur, seen = parent_id, set()
    while cur is not None and cur not in seen:  # a row may not end up under itself
        if cur == row_id:
            raise GrowthDataError("不能把它放到自己下面")
        seen.add(cur)
        cur = con.execute(f"SELECT parent_id FROM {table} WHERE id=?", (cur,)).fetchone()[0]


def create_goal(con, data: dict, source_ref: str | None = None, commit: bool = True) -> dict:
    f = _goal_fields(data, partial=False)
    _check_parent(con, "growth_goals", None, f.get("parent_id"))
    cols = list(f) + ["source_ref"]
    gid = con.execute(f"INSERT INTO growth_goals({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                      (*f.values(), source_ref)).lastrowid
    _log(con, "goal", gid, "create", new=f["title"])
    if commit:
        con.commit()
    return _one(con, "growth_goals", gid)


def update_goal(con, goal_id: int, data: dict) -> dict:
    f = _goal_fields(data, partial=True)
    if "parent_id" in f:
        _check_parent(con, "growth_goals", goal_id, f["parent_id"])
    return _update(con, "growth_goals", "goal", goal_id, f)


def list_goals(con, archived: bool = False) -> list[dict]:
    goals = rows(con.execute("SELECT * FROM growth_goals WHERE deleted_at IS NULL AND (archived_at IS NULL OR ?) "
                             "ORDER BY CASE horizon WHEN 'short' THEN 0 WHEN 'mid' THEN 1 ELSE 2 END, priority DESC, id",
                             (archived,)))
    for g in goals:
        g["links"] = links_of(con, "goal", g["id"])
    return goals


# ---- skills ----------------------------------------------------------------------------------------------
def _skill_fields(data: dict, partial: bool) -> dict:
    out = {}
    if "name" in data or not partial:
        out["name"] = _clean(data.get("name"), "能力名称", required=True, limit=100)
    if "definition" in data:
        out["definition"] = _clean(data["definition"], "定义")
    if "knowledge" in data:
        items = [str(x).strip()[:300] for x in (data["knowledge"] or []) if str(x).strip()]
        out["knowledge"] = j(items[:100])
    if "focus" in data:
        if data["focus"] is not None and data["focus"] not in FOCUS:
            raise GrowthDataError(f"状态只能是 {FOCUS}")
        out["focus"] = data["focus"]
    if "sort" in data:
        out["sort"] = _int(data["sort"], "排序")
    if "parent_id" in data:
        out["parent_id"] = _int(data["parent_id"], "上级", allow_none=True)
    return out


def create_skill(con, data: dict, source_ref: str | None = None, commit: bool = True) -> dict:
    f = _skill_fields(data, partial=False)
    _check_parent(con, "growth_skills", None, f.get("parent_id"))
    cols = list(f) + ["source_ref"]
    try:
        sid = con.execute(f"INSERT INTO growth_skills({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                          (*f.values(), source_ref)).lastrowid
    except sqlite3.IntegrityError:
        raise GrowthDataError(f"已经有叫「{f['name']}」的能力了")
    _log(con, "skill", sid, "create", new=f["name"])
    if commit:
        con.commit()
    return skill(con, sid)


def update_skill(con, skill_id: int, data: dict) -> dict:
    f = _skill_fields(data, partial=True)
    if "parent_id" in f:
        _check_parent(con, "growth_skills", skill_id, f["parent_id"])
    try:
        _update(con, "growth_skills", "skill", skill_id, f)
    except sqlite3.IntegrityError:
        raise GrowthDataError("同一级下已经有这个名字的能力了")
    return skill(con, skill_id)


def _level_view(a: dict | None) -> dict | None:
    if not a:
        return None
    return {**a, "name": LEVELS[a["level"] - 1], "zh": LEVEL_ZH[a["level"] - 1], "evidence_label": EVIDENCE[a["evidence_type"]]}


def skill(con, skill_id: int) -> dict:
    s = _one(con, "growth_skills", skill_id)
    s["knowledge"] = json.loads(s["knowledge"] or "[]")
    s["assessments"] = [_level_view(a) for a in rows(con.execute(
        "SELECT * FROM skill_assessments WHERE skill_id=? ORDER BY id DESC", (skill_id,)))]
    s["level"] = s["assessments"][0] if s["assessments"] else None
    s["links"] = links_of(con, "skill", skill_id)
    return s


def list_skills(con, archived: bool = False) -> list[dict]:
    """Every skill with its current level (latest assessment), flat; the page builds the tree from parent_id."""
    out = rows(con.execute(
        "SELECT s.*, a.level, a.evidence_type, a.assessed_on, a.source AS level_source FROM growth_skills s "
        "LEFT JOIN skill_assessments a ON a.id = (SELECT max(id) FROM skill_assessments WHERE skill_id=s.id) "
        "WHERE s.deleted_at IS NULL AND (s.archived_at IS NULL OR ?) ORDER BY coalesce(s.parent_id, 0), s.sort, s.id",
        (archived,)))
    for s in out:
        s["knowledge"] = json.loads(s["knowledge"] or "[]")
        if s["level"]:
            s["level_name"] = LEVELS[s["level"] - 1]
    return out


def assess(con, skill_id: int, level: int, evidence_type: str, *, evidence_kind: str | None = None,
           evidence_id: int | None = None, note: str | None = None, source: str = "user",
           assessed_on: str | None = None, commit: bool = True) -> dict:
    """Adds one assessment (assessments are never edited). A level above 'Can Explain' needs evidence that is more
    than a self-assessment, and Can Apply or higher needs a project, exercise or real feedback behind it."""
    if not con.execute("SELECT 1 FROM growth_skills WHERE id=? AND deleted_at IS NULL", (skill_id,)).fetchone():
        raise GrowthDataError("没有这项能力")
    if not isinstance(level, int) or not 1 <= level <= 7:
        raise GrowthDataError("等级是 1–7")
    if evidence_type not in EVIDENCE:
        raise GrowthDataError(f"证据类型只能是 {list(EVIDENCE)}")
    if level >= 4 and evidence_type == "self":
        raise GrowthDataError("Can Explain 及以上要有证据（主动回忆、案例、练习、项目或反馈），不能只靠自评")
    if level >= 5 and evidence_type not in ("project", "exercise", "feedback"):
        raise GrowthDataError("Can Apply 及以上要有实践证据（项目、练习或真实反馈）")
    if (evidence_kind is None) != (evidence_id is None):
        raise GrowthDataError("证据记录要同时给出类型和编号")
    if evidence_kind is not None:
        if evidence_kind not in LINK_KINDS or not _exists(con, evidence_kind, evidence_id):
            raise GrowthDataError("找不到这条证据记录")
    elif evidence_type in ("project", "exercise", "feedback") and level >= 5:
        raise GrowthDataError("实践证据要指向一条记录（项目结果、任务或笔记）")
    if source not in ("user", "ai_confirmed", "import"):
        raise GrowthDataError("来源不对")
    aid = con.execute("INSERT INTO skill_assessments(skill_id, level, evidence_type, evidence_kind, evidence_id, note, source, assessed_on) "
                      "VALUES (?,?,?,?,?,?,?,?)",
                      (skill_id, level, evidence_type, evidence_kind, evidence_id, _clean(note, "说明"), source,
                       _date(assessed_on, "评估日期") or server_day().isoformat())).lastrowid
    if commit:
        con.commit()
    return _level_view(dict(con.execute("SELECT * FROM skill_assessments WHERE id=?", (aid,)).fetchone()))


# ---- projects ----------------------------------------------------------------------------------------------
def _project_fields(data: dict, partial: bool) -> dict:
    out = {}
    if "name" in data or not partial:
        out["name"] = _clean(data.get("name"), "项目名称", required=True, limit=200)
    if "objective" in data:
        out["objective"] = _clean(data["objective"], "目标")
    if "success_metrics" in data:
        out["success_metrics"] = j([str(x).strip()[:300] for x in (data["success_metrics"] or []) if str(x).strip()][:30])
    if "status" in data:
        if data["status"] not in STATUSES:
            raise GrowthDataError(f"状态只能是 {STATUSES}")
        out["status"] = data["status"]
    for k, label in (("start_on", "开始日期"), ("due_on", "截止日期")):
        if k in data:
            out[k] = _date(data[k], label)
    return out


def create_project(con, data: dict, source_ref: str | None = None, commit: bool = True) -> dict:
    f = _project_fields(data, partial=False)
    cols = list(f) + ["source_ref"]
    pid = con.execute(f"INSERT INTO growth_projects({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                      (*f.values(), source_ref)).lastrowid
    _log(con, "project", pid, "create", new=f["name"])
    if commit:
        con.commit()
    return project(con, pid)


def update_project(con, project_id: int, data: dict) -> dict:
    _update(con, "growth_projects", "project", project_id, _project_fields(data, partial=True))
    return project(con, project_id)


def progress(tasks: list[dict]) -> dict:
    live = [t for t in tasks if not t.get("deleted_at")]
    done = [t for t in live if t["status"] == "done" and (t.get("deliverable") or "").strip()]
    return {"tasks": len(live), "done": len(done),
            "done_without_deliverable": sum(t["status"] == "done" and not (t.get("deliverable") or "").strip() for t in live),
            "ratio": round(len(done) / len(live), 3) if live else None}


def project(con, project_id: int) -> dict:
    p = _one(con, "growth_projects", project_id)
    p["success_metrics"] = json.loads(p["success_metrics"] or "[]")
    p["tasks"] = rows(con.execute("SELECT * FROM project_tasks WHERE project_id=? AND deleted_at IS NULL ORDER BY sort, id",
                                  (project_id,)))
    p["results"] = rows(con.execute("SELECT * FROM project_results WHERE project_id=? ORDER BY recorded_on, id", (project_id,)))
    p["progress"] = progress(p["tasks"])
    p["links"] = links_of(con, "project", project_id)
    return p


def list_projects(con, archived: bool = False) -> list[dict]:
    ids = [r[0] for r in con.execute("SELECT id FROM growth_projects WHERE deleted_at IS NULL AND (archived_at IS NULL OR ?) "
                                     "ORDER BY CASE status WHEN 'active' THEN 0 WHEN 'planned' THEN 1 WHEN 'paused' THEN 2 ELSE 3 END, id",
                                     (archived,))]
    return [project(con, i) for i in ids]


def add_task(con, project_id: int, data: dict, source_ref: str | None = None, commit: bool = True) -> dict:
    if not con.execute("SELECT 1 FROM growth_projects WHERE id=? AND deleted_at IS NULL", (project_id,)).fetchone():
        raise GrowthDataError("没有这个项目")
    title = _clean(data.get("title"), "任务", required=True, limit=300)
    sort = data.get("sort")
    sort = _int(sort, "排序", allow_none=True)
    if sort is None:
        sort = con.execute("SELECT coalesce(max(sort), -1) + 1 FROM project_tasks WHERE project_id=?", (project_id,)).fetchone()[0]
    tid = con.execute("INSERT INTO project_tasks(project_id, title, deliverable, sort, source_ref) VALUES (?,?,?,?,?)",
                      (project_id, title, _clean(data.get("deliverable"), "交付物"), sort, source_ref)).lastrowid
    _log(con, "task", tid, "create", new=title)
    if commit:
        con.commit()
    return _one(con, "project_tasks", tid)


def server_day() -> date:
    """The container's own date (UTC). Not the learner's day: from 4 or 5 PM in Vancouver it is already tomorrow.
    It is only a fallback for a request that sent no date; tests/test_learner_day.py keeps every other use out."""
    return datetime.now(timezone.utc).date()


def learner_today(value, field: str = "日期") -> str:
    """"Today" as the learner's device sees it, for a record dated the moment it is made (a task marked done, an
    AI proposal accepted). The page sends its own date; it may differ from the server's UTC day by one day at most
    (time zones span UTC-12 to UTC+14), anything further is refused. Without one (an old page still open), the
    server's day is used."""
    server = server_day()
    if value in (None, ""):
        return server.isoformat()
    d = _date(value, field)
    if abs(date.fromisoformat(d).toordinal() - server.toordinal()) > 1:
        raise GrowthDataError(f"{field}只能是今天")
    return d


def _done_day(value) -> str:
    """The day a task is marked done. The container's clock is UTC, so in Vancouver every task finished after 4 or
    5 PM used to land on tomorrow (and a Sunday evening one in next week's review)."""
    return learner_today(value, "完成日期")


def update_task(con, task_id: int, data: dict) -> dict:
    f = {}
    if "title" in data:
        f["title"] = _clean(data["title"], "任务", required=True, limit=300)
    for k, label in (("deliverable", "交付物"), ("evidence", "完成证据")):
        if k in data:
            f[k] = _clean(data[k], label)
    if "sort" in data:
        f["sort"] = _int(data["sort"], "排序")
    if "status" in data:
        if data["status"] not in TASK_STATUSES:
            raise GrowthDataError(f"状态只能是 {TASK_STATUSES}")
        f["status"] = data["status"]
        old = _one(con, "project_tasks", task_id)
        if data["status"] == "done" and old["status"] != "done":
            f["done_at"] = _done_day(data.get("done_on"))
        elif data["status"] != "done":
            f["done_at"] = None
    return _update(con, "project_tasks", "task", task_id, f)


def add_result(con, project_id: int, data: dict) -> dict:
    if not con.execute("SELECT 1 FROM growth_projects WHERE id=? AND deleted_at IS NULL", (project_id,)).fetchone():
        raise GrowthDataError("没有这个项目")
    metric = _clean(data.get("metric"), "指标", required=True, limit=200)
    value = data.get("value")
    if value not in (None, ""):
        try:
            value = float(value)
        except (TypeError, ValueError):
            raise GrowthDataError("数值要是数字；文字结果写在说明里")
    else:
        value = None
    value_text, note = _clean(data.get("value_text"), "结果", limit=500), _clean(data.get("note"), "说明")
    if value is None and not value_text:
        raise GrowthDataError("结果要有数值或文字")
    rid = con.execute("INSERT INTO project_results(project_id, metric, value, value_text, note, recorded_on) "
                      "VALUES (?,?,?,?,?,?)",
                      (project_id, metric, value, value_text, note, _date(data.get("recorded_on"), "日期") or server_day().isoformat())).lastrowid
    con.commit()
    return _one(con, "project_results", rid)


# ---- reading reviews ---------------------------------------------------------------------------------------
def _norm_url(url: str | None, strict: bool = True) -> str | None:
    """A link as a comparison key (no scheme, www, query, fragment or trailing slash). Only the learner's own input
    is checked (strict); links stored by other imports are compared as they are."""
    if not url:
        return None
    url = url.strip()
    if not re.match(r"^https?://", url, re.I):
        if strict:
            raise GrowthDataError("链接要以 http:// 或 https:// 开头")
        return url.lower()
    key = re.sub(r"^https?://(www\.)?", "", re.sub(r"[#?].*$", "", url), flags=re.I)
    return key.rstrip("/").lower()


def find_source(con, url: str | None = None, title: str | None = None) -> dict | None:
    """The existing source for a link; with no link, the article saved earlier under exactly this title (books and
    episodes are picked by id, never matched by title: two works may share a name)."""
    key = _norm_url(url)
    if key:
        for r in rows(con.execute("SELECT id, title, external_url FROM books WHERE external_url IS NOT NULL")):
            if _norm_url(r["external_url"], strict=False) == key:
                return r
    if title:  # with a new link, only an article saved earlier without any link can be the same one
        r = con.execute("SELECT id, title, external_url FROM books WHERE lower(trim(title))=lower(trim(?)) "
                        "AND source_type='article'" + (" AND external_url IS NULL" if key else "") + " ORDER BY id LIMIT 1",
                        (title,)).fetchone()
        if r:
            return dict(r)
    return None


def add_article(con, data_dir: Path, *, title: str, url: str | None = None, author: str | None = None,
                text: str | None = None, match_title: bool = True) -> dict:
    """An article as a source (a books row with source_type 'article'), or the one already there for this link
    or title. The text given (often an excerpt pasted after reading) becomes a readable, annotatable Markdown
    file; nothing is sent to a model. It commits (the chapter writer does). Returns {"book_id", "created"}."""
    title = _clean(title, "标题", required=True, limit=300)
    # match_title=False: the caller knows this page by its own id (an import), so a shared title is not a match
    found = find_source(con, url, title if match_title else None)
    if found:
        return {"book_id": found["id"], "created": False}
    body = (text or "").strip()
    if len(body) > 2_000_000:
        raise GrowthDataError("正文太长")
    md = f"# {title}\n\n" + (f"来源：{url}\n\n" if url else "") + (body or "（只记了标题，没有保存原文）")
    sha = hashlib.sha256(md.encode("utf-8")).hexdigest()
    dest = data_dir / "books" / f"article-{sha[:16]}.md"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(md, encoding="utf-8")
    pages, chapters = ingest.markdown_structure(md, title)
    book_id = con.execute(
        "INSERT INTO books(title, source_path, author, file_sha256, status, format, source_type, external_url, page_count) "
        "VALUES (?,?,?,?,?,?,?,?,?)",
        (title, str(dest), _clean(author, "作者", limit=200), sha, "ready", "md", "article", url and url.strip(), len(pages))).lastrowid
    con.executemany("INSERT OR REPLACE INTO pages(book_id, page, text, method) VALUES (?,?,?,?)",
                    [(book_id, i + 1, t, "text") for i, t in enumerate(pages)])
    ingest.write_chapters(con, book_id, chapters, pages, clean=False)  # commits
    con.execute("UPDATE chapters SET map_status='not_planned' WHERE book_id=?", (book_id,))  # never mapped unasked
    con.commit()
    return {"book_id": book_id, "created": True}


def _review_fields(data: dict) -> dict:
    out = {}
    if "read_on" in data:
        out["read_on"] = _date(data["read_on"], "阅读日期")
    for k, label, n in (("domain", "领域", 100), ("topic", "核心主题", 500)):
        if k in data:
            out[k] = _clean(data[k], label, limit=n)
    if "status" in data:
        if data["status"] not in ("reading", "done"):
            raise GrowthDataError("状态只能是 reading / done")
        out["status"] = data["status"]
    return out


def check_review_fields(data: dict) -> dict:
    return _review_fields(data)


def create_review(con, book_id: int, data: dict | None = None, commit: bool = True) -> dict:
    b = con.execute("SELECT title FROM books WHERE id=?", (book_id,)).fetchone()
    if not b:
        raise GrowthDataError("没有这个来源")
    f = _review_fields(data or {})
    cols = ["book_id", "source_title", *f]
    rid = con.execute(f"INSERT INTO reading_reviews({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                      (book_id, b["title"], *f.values())).lastrowid
    _log(con, "review", rid, "create", new=b["title"])
    if commit:
        con.commit()
    return review(con, rid)


def update_review(con, review_id: int, data: dict) -> dict:
    _update(con, "reading_reviews", "review", review_id, _review_fields(data))
    return review(con, review_id)


def review(con, review_id: int) -> dict:
    """One reading with its four parts kept apart: the source, the learner's notes, their reflections (both from
    notes), and AI output about the source (ai_outputs); plus highlights, questions and links."""
    r = _one(con, "reading_reviews", review_id)
    if r["book_id"]:
        b = con.execute("SELECT id, title, author, external_url, source_type, format FROM books WHERE id=?", (r["book_id"],)).fetchone()
        r["source"] = dict(b) if b else None
    else:
        r["source"] = None
    notes = rows(con.execute("SELECT id, kind, title, body, tags, version, created_at, updated_at FROM notes "
                             "WHERE review_id=? AND deleted_at IS NULL ORDER BY id", (review_id,)))
    for n in notes:
        n["tags"] = json.loads(n["tags"] or "[]")
    r["my_notes"] = [n for n in notes if n["kind"] != "reflection"]
    r["my_reflections"] = [n for n in notes if n["kind"] == "reflection"]
    r["highlights"] = rows(con.execute(
        "SELECT id, kind, quote, page, anchor, status, created_at FROM annotations WHERE book_id=? AND deleted_at IS NULL "
        "ORDER BY page, id", (r["book_id"],))) if r["book_id"] else []
    r["ai"] = rows(con.execute("SELECT id, task, status, created_at, saved_at FROM ai_outputs WHERE book_id=? AND deleted_at IS NULL "
                               "ORDER BY id DESC", (r["book_id"],))) if r["book_id"] else []
    r["links"] = links_of(con, "review", review_id)
    return r


def list_reviews(con, q: str = "", domain: str | None = None) -> list[dict]:
    sql = ("SELECT r.*, b.author, b.external_url, b.source_type, "
           "(SELECT count(*) FROM notes n WHERE n.review_id=r.id AND n.deleted_at IS NULL) notes, "
           "(SELECT count(*) FROM annotations a WHERE a.book_id=r.book_id AND a.deleted_at IS NULL) highlights "
           "FROM reading_reviews r LEFT JOIN books b ON b.id=r.book_id WHERE r.deleted_at IS NULL")
    args: list = []
    if q:
        sql += " AND (r.source_title LIKE ? OR r.topic LIKE ? OR EXISTS (SELECT 1 FROM notes n WHERE n.review_id=r.id AND n.deleted_at IS NULL AND n.body LIKE ?))"
        args += [f"%{q}%"] * 3
    if domain:
        sql += " AND r.domain=?"
        args.append(domain)
    return rows(con.execute(sql + " ORDER BY coalesce(r.read_on, r.created_at) DESC, r.id DESC", args))


def add_review_note(con, review_id: int, body: str, kind: str = "note", title: str | None = None, tags=None) -> dict:
    """The learner's own note or reflection on a reading, saved through notes (every later edit keeps a version)."""
    from . import notes as notes_mod
    r = _one(con, "reading_reviews", review_id)
    if r["deleted_at"]:
        raise GrowthDataError("这条阅读复盘已删除")
    if kind not in ("note", "reflection"):
        raise GrowthDataError("只能是笔记或思考")
    title = _clean(title, "标题", limit=200)
    n = notes_mod.create(con, body, book_id=r["book_id"], tags=tags)
    con.execute("UPDATE notes SET kind=?, title=?, review_id=? WHERE id=?", (kind, title, review_id, n["id"]))
    con.commit()
    return {**n, "kind": kind, "title": title, "review_id": review_id}


def _monday(value) -> str:
    d = _date(value, "周")
    if not d or date.fromisoformat(d).weekday() != 0:
        raise GrowthDataError("周复盘要写明是哪一周（那一周的星期一）")
    return d


def add_journal(con, body: str, title: str | None = None, tags=None, kind: str = "journal") -> dict:
    """A journal entry, or the learner's own words for one week (kind weekly: the title is that week's Monday)."""
    from . import notes as notes_mod
    if kind not in ("journal", "weekly"):
        raise GrowthDataError("只能是日志或周复盘")
    title = _monday(title) if kind == "weekly" else _clean(title, "标题", limit=200)
    n = notes_mod.create(con, body, tags=tags)
    con.execute("UPDATE notes SET kind=?, title=? WHERE id=?", (kind, title, n["id"]))
    con.commit()
    return {**n, "kind": kind, "title": title}


# ---- learning resources (migration 15) ------------------------------------------------------------------------
def _links(value) -> str:
    """[{title, url}] with http(s) links only; anything else is refused instead of being stored as a link."""
    out = []
    for x in value or []:
        url = str((x or {}).get("url") or "").strip() if isinstance(x, dict) else str(x).strip()
        if not url:
            continue
        if not re.match(r"^https?://\S+$", url, re.I):
            raise GrowthDataError("链接要以 http:// 或 https:// 开头")
        title = (str(x.get("title") or "").strip() if isinstance(x, dict) else "") or url
        out.append({"title": title[:200], "url": url[:1000]})
    return j(out[:20])


def _resource_fields(con, data: dict, partial: bool) -> dict:
    out = {}
    if "title" in data or not partial:
        out["title"] = _clean(data.get("title"), "标题", required=True, limit=300)
    for k, label, n in (("author", "作者", 200), ("format", "形式", 100), ("body", "说明", MAX_TEXT)):
        if k in data:
            out[k] = _clean(data[k], label, limit=n)
    if "tier" in data:
        if data["tier"] not in TIERS:
            raise GrowthDataError(f"分类只能是 {tuple(TIERS)}")
        out["tier"] = data["tier"]
    if "status" in data:
        if data["status"] not in RESOURCE_STATUSES:
            raise GrowthDataError(f"状态只能是 {RESOURCE_STATUSES}")
        out["status"] = data["status"]
    if "links" in data:
        out["links"] = _links(data["links"])
    if "sort" in data:
        out["sort"] = _int(data["sort"], "排序")
    for k, kind, label in (("skill_id", "skill", "能力"), ("book_id", "book", "来源")):
        if k in data:
            out[k] = _int(data[k], label, allow_none=True)
            if out[k] is not None and not _exists(con, kind, out[k]):
                raise GrowthDataError(f"没有这个{label}")
    return out


def _resource_view(r: dict) -> dict:
    r["links"] = json.loads(r["links"] or "[]")
    return r


def create_resource(con, data: dict, source_ref: str | None = None, commit: bool = True) -> dict:
    f = _resource_fields(con, data, partial=False)
    cols = list(f) + ["source_ref"]
    rid = con.execute(f"INSERT INTO growth_resources({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                      (*f.values(), source_ref)).lastrowid
    _log(con, "resource", rid, "create", new=f["title"])
    if commit:
        con.commit()
    return _resource_view(_one(con, "growth_resources", rid))


def update_resource(con, resource_id: int, data: dict) -> dict:
    return _resource_view(_update(con, "growth_resources", "resource", resource_id, _resource_fields(con, data, partial=True)))


def list_resources(con, archived: bool = False) -> list[dict]:
    order = "CASE r.tier " + " ".join(f"WHEN '{t}' THEN {i}" for i, t in enumerate(TIERS)) + " END"
    return [_resource_view(r) for r in rows(con.execute(
        "SELECT r.*, b.title AS book_title FROM growth_resources r LEFT JOIN books b ON b.id=r.book_id "
        f"WHERE r.deleted_at IS NULL AND (r.archived_at IS NULL OR ?) ORDER BY coalesce(r.skill_id, 0), {order}, r.sort, r.id",
        (archived,)))]


def list_journal(con, kind: str = "journal", q: str = "", tag: str | None = None) -> list[dict]:
    """Journal entries (newest first) or weekly reviews (newest week first), each with its links."""
    if kind not in ("journal", "weekly"):
        raise GrowthDataError("只能是日志或周复盘")
    sql = "SELECT id, kind, title, body, tags, version, created_at, updated_at FROM notes WHERE kind=? AND deleted_at IS NULL"
    args: list = [kind]
    if q.strip():
        like = "%" + q.strip().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        sql += " AND (body LIKE ? ESCAPE '\\' OR title LIKE ? ESCAPE '\\' OR tags LIKE ? ESCAPE '\\')"
        args += [like] * 3
    out = rows(con.execute(sql + (" ORDER BY title DESC, id DESC" if kind == "weekly" else " ORDER BY id DESC"), args))
    for n in out:
        n["tags"] = json.loads(n["tags"] or "[]")
        n["links"] = links_of(con, "note", n["id"])
    return [n for n in out if not tag or tag in n["tags"]]


def week_evidence(con, start, tz_minutes: int = 0) -> dict:
    """What the records show for one week (Monday to Sunday), counted from rows only: nothing here is written by a
    model. Timestamps are stored in UTC, so tz_minutes (the learner's offset, e.g. -420) decides which day they
    fall on; plain dates (read on, assessed on, recorded on, a task's done_at) are compared as written. done_at is
    the learner's own day, sent by the page when the task is marked done (see _done_day)."""
    start = _monday(start)
    if not isinstance(tz_minutes, int) or abs(tz_minutes) > 14 * 60:
        raise GrowthDataError("时区不对")
    end = date.fromordinal(date.fromisoformat(start).toordinal() + 7).isoformat()
    local = lambda col: f"date({col}, '{tz_minutes:+d} minutes')"  # noqa: E731  (an int checked above)
    span = lambda expr: f"{expr} >= ? AND {expr} < ?"  # noqa: E731
    a = (start, end)
    reviews = rows(con.execute(
        "SELECT id, source_title, status, read_on FROM reading_reviews WHERE deleted_at IS NULL AND "
        f"{span('coalesce(read_on, ' + local('created_at') + ')')} ORDER BY id", a))
    notes_n = dict(con.execute(
        "SELECT coalesce(sum(kind='reflection'), 0) AS reflections, coalesce(sum(kind IS NOT 'reflection'), 0) AS notes FROM notes "
        f"WHERE review_id IS NOT NULL AND deleted_at IS NULL AND {span(local('created_at'))}", a).fetchone())
    journal = con.execute(f"SELECT count(*) FROM notes WHERE kind='journal' AND deleted_at IS NULL AND {span(local('created_at'))}",
                          a).fetchone()[0]
    tasks = rows(con.execute(
        "SELECT t.id, t.title, t.deliverable, p.id AS project_id, p.name AS project FROM project_tasks t "
        "JOIN growth_projects p ON p.id=t.project_id WHERE t.deleted_at IS NULL AND p.deleted_at IS NULL AND t.status='done' "
        f"AND {span('t.done_at')} ORDER BY t.done_at, t.id", a))
    results = rows(con.execute(
        "SELECT r.id, r.metric, r.value, r.value_text, r.recorded_on, p.name AS project FROM project_results r "
        f"JOIN growth_projects p ON p.id=r.project_id WHERE p.deleted_at IS NULL AND {span('r.recorded_on')} ORDER BY r.id", a))
    assessments = rows(con.execute(
        "SELECT a.id, a.level, a.evidence_type, a.assessed_on, s.id AS skill_id, s.name AS skill FROM skill_assessments a "
        f"JOIN growth_skills s ON s.id=a.skill_id WHERE s.deleted_at IS NULL AND a.source <> 'import' AND {span('a.assessed_on')} "
        "ORDER BY a.id", a))
    for x in assessments:
        x["level_name"], x["evidence_label"] = LEVELS[x["level"] - 1], EVIDENCE[x["evidence_type"]]
    return {"start": start, "end": end, "reviews": reviews, "notes": notes_n["notes"], "reflections": notes_n["reflections"],
            "journal": journal, "tasks": tasks, "results": results, "assessments": assessments}


# ---- archive / delete ---------------------------------------------------------------------------------------
TABLES = {"goal": "growth_goals", "skill": "growth_skills", "project": "growth_projects", "task": "project_tasks",
          "review": "reading_reviews", "resource": "growth_resources"}


def skill_gaps(con) -> list[dict]:
    """For each skill in focus (active first, then next): what the records do not show yet, and the next resource
    to study. Fixed rules over rows, no model: the same records always give the same answer. A count of 0 means
    nothing is recorded, never that nothing was done."""
    out = []
    resources = list_resources(con)
    live = {"review": {r[0] for r in con.execute("SELECT id FROM reading_reviews WHERE deleted_at IS NULL")},
            "project": {r[0] for r in con.execute("SELECT id FROM growth_projects WHERE deleted_at IS NULL AND archived_at IS NULL")}}
    for s in [x for x in list_skills(con) if x["focus"] in ("active", "next")]:
        links = links_of(con, "skill", s["id"])
        mine = [r for r in resources if r["skill_id"] == s["id"]]
        essential = [r for r in mine if r["tier"] == "essential"]
        todo = [r for r in mine if r["status"] != "done"]
        nxt = next((r for r in todo if r["status"] == "doing"), todo[0] if todo else None)
        readings = sum(1 for l in links if l["kind"] == "review" and l["ref_id"] in live["review"])   # a deleted one keeps its link
        projects = sum(1 for l in links if l["kind"] == "project" and l["ref_id"] in live["project"])
        gaps = []
        if not s["level"]:
            gaps.append({"code": "unassessed", "text": "还没有评估过"})
        elif s["evidence_type"] == "self":   # the level shown rests on the latest assessment
            gaps.append({"code": "self_only", "text": "等级只有自评，没有主动回忆、练习、项目或真实反馈的证据"})
        if not mine:
            gaps.append({"code": "no_resources", "text": "还没有列学习资源"})
        elif not essential:
            gaps.append({"code": "no_essential", "text": "资源里没有标为必读的"})
        elif any(r["status"] != "done" for r in essential):
            gaps.append({"code": "essential_unread", "text": f"必读资源读完 {sum(r['status'] == 'done' for r in essential)}/{len(essential)}"})
        if not readings:
            gaps.append({"code": "no_reading", "text": "没有关联到这项能力的阅读复盘"})
        if not projects:
            gaps.append({"code": "no_project", "text": "没有关联到这项能力的实战项目"})
        out.append({"skill_id": s["id"], "name": s["name"], "focus": s["focus"], "level": s["level"], "gaps": gaps,
                    "resources": {"total": len(mine), "done": sum(r["status"] == "done" for r in mine)},
                    "readings": readings, "projects": projects,
                    "next_resource": nxt and {k: nxt[k] for k in ("id", "title", "author", "format", "tier", "status", "links")}})
    out.sort(key=lambda g: g["focus"] != "active")
    return out


def set_archived(con, entity: str, row_id: int, on: bool) -> dict:
    if entity not in ("goal", "skill", "project", "resource"):
        raise GrowthDataError("这种记录不能归档")
    return _set_flag(con, TABLES[entity], entity, row_id, "archived_at", on)


def set_deleted(con, entity: str, row_id: int, on: bool) -> dict:
    """Soft delete. Nothing linked to the row (notes, highlights, other goals) is touched; its links stay and
    show again when it is restored."""
    if entity not in TABLES:
        raise GrowthDataError("这种记录不能删除")
    return _set_flag(con, TABLES[entity], entity, row_id, "deleted_at", on)


def snapshot(con, archived: bool = False) -> dict:
    """Everything the 个人成长 pages read at once (also the export the Claude project reads); archived goals,
    skills and projects are included only when asked for."""
    return {"goals": list_goals(con, archived), "skills": list_skills(con, archived), "projects": list_projects(con, archived),
            "reviews": list_reviews(con), "resources": list_resources(con, archived), "gaps": skill_gaps(con), "tiers": TIERS, "levels": LEVELS, "levels_zh": LEVEL_ZH, "evidence": EVIDENCE,
            "horizons": HORIZONS}
