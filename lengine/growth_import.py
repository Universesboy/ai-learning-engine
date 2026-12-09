"""One-time move of the old 个人成长 Markdown files (DATA/growth) into goals, skills, projects and resources.

preview() reads the files and lists what would be created, marking what an earlier run already made (matched by
source_ref, the file plus the item's name), so nothing is created twice. apply() writes that list in one
transaction. The Markdown files are only read: they stay on the page as 原始文档.

What is read, and from where:
- growth-map.md, 「三层目标」: lines like **近期（到 2027-03-01）**：text, with the bullets under them as the
  completion criteria;
- capabilities.md: the table 领域 | 状态 | 当前等级 | 最近证据 | 日期 (one skill each; the level becomes an assessment
  marked as imported self-assessment, never upgraded), and the bullets under ### headings as the skill's knowledge;
- projects/*.md: # 项目卡：name, 截止 date, ## 目标, ## 执行步骤 (numbered: tasks), ## 成功指标, ## 交付物;
- resources/*.md (not README): # 资源库：skill name, then one resource per top-level list item under each ## heading
  (Essential / Deep-Dive / Practical / Case Studies / Reference). The item's text is kept word for word as the
  resource's description; nothing is summarised or rewritten.
Weekly reviews, the journal and integration.md are not converted: they stay readable as documents (integration.md is
a table of untested ideas an assistant wrote, so it is not turned into links that would read as the learner's own).
"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

from . import growth_store as gs

FOCUS_WORDS = {"活跃": "active", "下一个": "next", "候选": "candidate", "暂缓": "paused", "项目内小步骤": "candidate"}
STATUS_WORDS = {"进行中": "active", "计划": "planned", "暂停": "paused", "完成": "done", "已完成": "done"}
HORIZON_WORDS = {"近期": "short", "中期": "mid", "长期": "long"}
TIER_WORDS = {"essential": "essential", "deep": "deep", "practical": "practical", "case": "case", "reference": "reference"}
MD_LINK = re.compile(r"\[([^\]]+)\]\((https?://(?:[^()\s]|\([^()\s]*\))+)\)")
DATE = re.compile(r"(20\d\d-\d\d-\d\d)")


def _read(root: Path, rel: str) -> str | None:
    p = root / rel
    return p.read_text(encoding="utf-8", errors="replace") if p.is_file() else None


def _sections(text: str, level: int = 2) -> dict[str, str]:
    """Body under each heading of this level, keyed by the heading text."""
    out, cur, buf = {}, None, []
    mark = "#" * level + " "
    for line in text.splitlines():
        if line.startswith(mark):
            if cur is not None:
                out[cur] = "\n".join(buf).strip()
            cur, buf = line[len(mark):].strip(), []
        elif cur is not None:
            buf.append(line)
    if cur is not None:
        out[cur] = "\n".join(buf).strip()
    return out


def _first_sentence(text: str) -> str:
    m = re.match(r"(.+?[。；!?！？])", text)
    return (m.group(1) if m else text).rstrip("。；").strip()[:200]


def _level(word: str) -> int | None:
    """'Can Apply' -> 5; a range such as 'Unfamiliar–Learning' takes the lower end; anything else (未评估) -> None."""
    first = re.split(r"\s*[–—-]\s*(?=[A-Z])", word.strip())[0].strip().lower()
    for i, name in enumerate(gs.LEVELS):
        if first == name.lower():
            return i + 1
    return None


def _base_name(name: str) -> str:
    return re.split(r"[（(]", name)[0].strip()


def parse_goals(text: str) -> list[dict]:
    body = next((v for k, v in _sections(text).items() if "目标" in k), "")
    goals, cur = [], None
    for line in body.splitlines():
        m = re.match(r"^\*\*(近期|中期|长期)[^*]*\*\*\s*[:：]\s*(.+)$", line.strip())
        if m:
            head = line.strip().split("**")[1]
            cur = {"horizon": HORIZON_WORDS[m.group(1)], "title": _first_sentence(m.group(2)),
                   "description": m.group(2).strip(), "due_on": (DATE.search(head) or [None])[0], "criteria": []}
            goals.append(cur)
        elif cur and re.match(r"^\s*[-*]\s+", line):
            cur["criteria"].append(re.sub(r"^\s*[-*]\s+", "", line).strip())
    out, seen = [], set()
    for g in goals:
        g["done_criteria"] = "\n".join(g.pop("criteria")) or None
        # keyed by the goal's own words, so moving lines around in the file never changes which goal a key means
        g["source_ref"] = f"md:growth-map.md#goal:{g['horizon']}:{hashlib.sha256(g['title'].encode()).hexdigest()[:10]}"
        if g["source_ref"] not in seen:
            seen.add(g["source_ref"])
            out.append(g)
    return out


def parse_skills(text: str) -> list[dict]:
    skills = []
    for line in text.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if not line.strip().startswith("|") or len(cells) < 5 or cells[0] in ("领域", "") or set(cells[0]) <= set("-: "):
            continue
        name, status, level, evidence, day = cells[:5]
        if any(s["name"].lower() == name.lower() for s in skills):  # a repeated row: the first one counts
            continue
        skills.append({"name": name, "focus": FOCUS_WORDS.get(status), "level": _level(level), "level_text": level,
                       "evidence": None if evidence in ("—", "-", "") else evidence, "assessed_on": (DATE.search(day) or [None])[0],
                       "knowledge": [], "source_ref": f"md:capabilities.md#skill:{name.lower()}"})
    for head, body in _sections(text, 3).items():
        target = next((s for s in skills if s["name"].lower() == head.lower()), None)
        if not target:  # a heading without the bracket part, when only one row can be meant
            same = [s for s in skills if _base_name(s["name"]).lower() == _base_name(head).lower()]
            target = same[0] if len(same) == 1 else None
        if target:
            target["knowledge"] = [re.sub(r"^\s*[-*]\s+", "", l).strip() for l in body.splitlines() if re.match(r"^\s*[-*]\s+", l)]
    return skills


def parse_project(rel: str, text: str) -> dict | None:
    m = re.search(r"^#\s+(?:项目卡[:：]\s*)?(.+)$", text, re.M)
    if not m:
        return None
    secs = _sections(text)
    head = text[m.end():].split("\n## ", 1)[0]
    status = next((v for k, v in STATUS_WORDS.items() if re.search(rf"状态[:：]\s*{k}", head)), "active")
    due = re.search(r"截止[:：]\s*(20\d\d-\d\d-\d\d)", head)
    start = re.search(r"开始[:：]\s*(20\d\d-\d\d-\d\d)", head)

    def items(name: str, numbered: bool = False) -> list[str]:
        body = next((v for k, v in secs.items() if k.startswith(name)), "")
        pat = r"^\s*\d+[.)、]\s+" if numbered else r"^\s*(?:[-*]|\d+[.)、])\s+"
        return [re.sub(pat, "", l).strip() for l in body.splitlines() if re.match(pat, l)]

    objective = next((v for k, v in secs.items() if k.startswith("目标")), "").strip()
    deliverables = next((v for k, v in secs.items() if k.startswith("交付物")), "").strip()
    if deliverables:
        objective = f"{objective}\n\n交付物：{deliverables}".strip()
    return {"name": m.group(1).strip()[:200], "objective": objective or None, "status": status,
            "start_on": start and start.group(1), "due_on": due and due.group(1),
            "success_metrics": items("成功指标"), "tasks": items("执行步骤", numbered=True), "source_ref": f"md:{rel}"}


def _item_title(first: str) -> tuple[str, str | None, str | None, str]:
    """(title, author, format, the rest of the first line) of one resource item.
    '**Title** ｜ Author ｜ Format' when the item opens in bold; otherwise the words before the first colon, full
    stop or bracket are the title and the whole line stays as the description."""
    m = re.match(r"^\*\*(.+?)\*\*\s*(.*)$", first)
    if m:
        title = m.group(1).strip().strip("“”\"")
        tail = m.group(2).strip()
        if not re.match(r"^[｜|]", tail):  # '**Name** the rest of a sentence': no author or format was given
            return title[:300], None, None, tail
        parts = [p.strip() for p in re.split(r"\s*[｜|]\s*", tail.lstrip("｜| ")) if p.strip()]
        short = lambda x, n: len(x) <= n and not re.search(r"[。：\[]", x)  # noqa: E731
        author = parts[0] if parts and short(parts[0], 80) else None
        fmt = parts[1] if author and len(parts) > 1 and short(parts[1], 40) else None
        rest = parts[(1 if author else 0) + (1 if fmt else 0):]
        return title[:300], author, fmt, " ｜ ".join(rest)
    plain = MD_LINK.sub(lambda x: x.group(1).replace("：", "\0").replace("。", "\1"), first)
    title = re.split(r"[：。（(]", plain, maxsplit=1)[0].replace("\0", "：").replace("\1", "。").strip(" *“”")
    return (title or plain)[:300], None, None, first


def parse_resources(rel: str, text: str) -> list[dict]:
    m = re.search(r"^#[ \t]+(?:资源库[:：]\s*)?(.+)$", text, re.M)
    skill = _base_name(m.group(1)) if m else None
    out, seen, texts = [], set(), set()
    for head, body in _sections(text).items():
        tier = next((v for k, v in TIER_WORDS.items() if head.lower().startswith(k)), None)
        if not tier:
            continue
        items, cur = [], None
        for line in body.splitlines():
            if re.match(r"^(?:[-*]|\d+[.)、])\s+", line):
                cur = [re.sub(r"^(?:[-*]|\d+[.)、])\s+", "", line).strip()]
                items.append(cur)
            elif cur is not None and line[:1].isspace() and line.strip():  # only indented lines continue an item
                cur.append(re.sub(r"^\s*[-*]\s+", "", line).strip())
            elif line.strip():  # a rule, a table or a closing paragraph ends the item and belongs to none
                cur = None
        for n, lines in enumerate(items):
            title, author, fmt, rest = _item_title(lines[0])
            if not title:  # an empty bullet: one bad line must not block the rest of the import
                continue
            body_text = "\n".join(x for x in [rest, *lines[1:]] if x).strip()[:gs.MAX_TEXT]
            whole = "\n".join(lines)
            links, urls = [], set()
            for t, u in MD_LINK.findall(whole):
                if u not in urls:
                    urls.add(u)
                    links.append({"title": t.strip(), "url": u})
            ref = f"md:{rel}#res:{hashlib.sha256(title.encode()).hexdigest()[:10]}"
            if whole in texts:  # the same item written twice
                continue
            texts.add(whole)
            if ref in seen:  # a second item with the same title is its own resource, keyed by its whole text
                ref = f"md:{rel}#res:{hashlib.sha256((title + chr(10) + whole).encode()).hexdigest()[:10]}"
                if ref in seen:
                    continue
            seen.add(ref)
            out.append({"title": title, "author": author, "format": fmt, "tier": tier, "body": body_text or None,
                        "links": links, "sort": n, "skill": skill, "source_ref": ref})
    return out


def _skill_for(con, name: str | None) -> dict | None:
    """The one live skill this resource list is about, matched on the name without its bracket part."""
    if not name:
        return None
    same = [dict(r) for r in con.execute("SELECT id, name FROM growth_skills WHERE deleted_at IS NULL")
            if _base_name(r["name"]).lower() == name.lower()]
    return same[0] if len(same) == 1 else None


def _exists(con, table: str, ref: str) -> bool:
    return bool(con.execute(f"SELECT 1 FROM {table} WHERE source_ref=?", (ref,)).fetchone())


def preview(con, root: Path) -> dict:
    goals = parse_goals(_read(root, "growth-map.md") or "")
    skills = parse_skills(_read(root, "capabilities.md") or "")
    projects = []
    pdir = root / "projects"
    if pdir.is_dir():
        for p in sorted(pdir.glob("*.md")):
            if p.name.lower() == "readme.md":
                continue
            proj = parse_project(f"projects/{p.name}", p.read_text(encoding="utf-8", errors="replace"))
            if proj:
                projects.append(proj)
    resources = []
    rdir = root / "resources"
    if rdir.is_dir():
        for p in sorted(rdir.glob("*.md")):
            if p.name.lower() != "readme.md":
                resources += parse_resources(f"resources/{p.name}", p.read_text(encoding="utf-8", errors="replace"))
    for r in resources:
        r["exists"] = _exists(con, "growth_resources", r["source_ref"])
        sk = _skill_for(con, r["skill"])
        # a skill that this same import is about to create counts as found
        r["skill_found"] = bool(sk) or sum(_base_name(s["name"]).lower() == (r["skill"] or "").lower() for s in skills) == 1
    for g in goals:
        g["exists"] = _exists(con, "growth_goals", g["source_ref"])
    for s in skills:
        s["exists"] = _exists(con, "growth_skills", s["source_ref"]) or bool(con.execute(
            "SELECT 1 FROM growth_skills WHERE lower(name)=lower(?) AND parent_id IS NULL AND deleted_at IS NULL", (s["name"],)).fetchone())
    for p in projects:
        p["exists"] = _exists(con, "growth_projects", p["source_ref"])
    new = lambda xs: sum(not x["exists"] for x in xs)  # noqa: E731
    return {"goals": goals, "skills": skills, "projects": projects, "resources": resources,
            "new": {"goals": new(goals), "skills": new(skills), "projects": new(projects), "resources": new(resources),
                    "assessments": sum(1 for s in skills if not s["exists"] and s["level"]),
                    "tasks": sum(len(p["tasks"]) for p in projects if not p["exists"])},
            "not_converted": ["reviews/ 周复盘", "journal.md", "integration.md"]}


def apply(con, root: Path) -> dict:
    """Creates what preview() lists as new, all or nothing. Running it again creates nothing."""
    plan = preview(con, root)
    made = {"goals": 0, "skills": 0, "projects": 0, "assessments": 0, "tasks": 0, "resources": 0}
    try:
        for g in plan["goals"]:
            if not g["exists"]:
                gs.create_goal(con, {k: g[k] for k in ("horizon", "title", "description", "done_criteria", "due_on")},
                               source_ref=g["source_ref"], commit=False)
                made["goals"] += 1
        for i, s in enumerate(plan["skills"]):
            if s["exists"]:
                continue
            sk = gs.create_skill(con, {"name": s["name"], "focus": s["focus"], "knowledge": s["knowledge"], "sort": i},
                                 source_ref=s["source_ref"], commit=False)
            made["skills"] += 1
            if s["level"]:
                # kept as what it was: Colin's self-assessment confirmed in the interview, not new evidence
                con.execute("INSERT INTO skill_assessments(skill_id, level, evidence_type, note, source, assessed_on) "
                            "VALUES (?,?,?,?,?,?)",
                            (sk["id"], s["level"], "self", f"从 capabilities.md 导入（原写 {s['level_text']}）"
                             + (f"：{s['evidence']}" if s["evidence"] else ""), "import", s["assessed_on"] or gs.server_day().isoformat()))
                made["assessments"] += 1
        for p in plan["projects"]:
            if p["exists"]:
                continue
            proj = gs.create_project(con, {k: p[k] for k in ("name", "objective", "status", "start_on", "due_on", "success_metrics")},
                                     source_ref=p["source_ref"], commit=False)
            made["projects"] += 1
            for n, t in enumerate(p["tasks"]):
                gs.add_task(con, proj["id"], {"title": t, "sort": n}, source_ref=f"{p['source_ref']}#task:{n}", commit=False)
                made["tasks"] += 1
        for r in plan["resources"]:
            if r["exists"]:
                continue
            sk = _skill_for(con, r["skill"])  # after the skills above exist; no match leaves it without a skill
            gs.create_resource(con, {**{k: r[k] for k in ("title", "author", "format", "tier", "body", "links", "sort")},
                                     "skill_id": sk and sk["id"]}, source_ref=r["source_ref"], commit=False)
            made["resources"] += 1
        con.commit()
    except BaseException:
        con.rollback()
        raise
    return {"created": made, **preview(con, root)}
