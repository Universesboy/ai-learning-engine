"""个人成长 as data (migration 14): goals, skills, assessments, projects, reading reviews, links, the one-time
import from the old Markdown files, and the guarantees that protect the learner's records. All data is made up."""
import importlib
import sqlite3

import pytest
from fastapi.testclient import TestClient

from lengine import db, growth_import as gi, growth_store as gs, notes

MAP = """# 测试地图

## 三层目标
**近期（到 2030-01-31）**：卖出第一份假产品。再做点别的。
- 过程指标：3 次假访谈
- 1 个假渠道

**中期（3–12 个月）**：找到一条假渠道。
**长期（1–5 年）**：成为假专家；以后再说。
"""
CAPS = """# 能力树
| 领域 | 状态 | 当前等级 | 最近证据 | 日期 |
|---|---|---|---|---|
| Alpha（聚焦 A） | 活跃 | Unfamiliar–Learning | 自评 | 2030-01-01 |
| Beta | 候选 | Can Apply | 做过假项目 | 2030-01-02 |
| Gamma | 暂缓 | 未评估 | — | — |

### Alpha（假的）
- 知识点一
- 知识点二
"""
PROJECT = """# 项目卡：假项目
状态：进行中 ｜ 开始：2030-01-01 ｜ 截止：2030-03-01

## 目标
做出一个假结果。

## 执行步骤
1. 第一步
2. 第二步

## 交付物
假文档。

## 成功指标
- 主指标：1 个假客户
"""


@pytest.fixture
def con():
    c = db.connect(":memory:")
    yield c
    c.close()


def write_md(root):
    (root / "projects").mkdir(parents=True)
    (root / "growth-map.md").write_text(MAP, encoding="utf-8")
    (root / "capabilities.md").write_text(CAPS, encoding="utf-8")
    (root / "projects" / "fake.md").write_text(PROJECT, encoding="utf-8")


def test_migration_adds_tables_and_keeps_old_rows(tmp_path):
    p = tmp_path / "engine.db"
    c = db.connect(p)
    c.execute("INSERT INTO books(title) VALUES ('旧书')")
    notes.create(c, "旧想法")
    c.close()
    c = db.connect(p)  # re-open: nothing migrates again
    assert c.execute("PRAGMA user_version").fetchone()[0] == db.SCHEMA_VERSION == 17
    assert c.execute("SELECT count(*) FROM books").fetchone()[0] == 1
    n = c.execute("SELECT kind, review_id, body FROM notes").fetchone()
    assert (n["kind"], n["review_id"], n["body"]) == (None, None, "旧想法")
    for t in ("growth_goals", "growth_skills", "skill_assessments", "growth_projects", "project_tasks",
              "project_results", "reading_reviews", "growth_changes", "ai_suggestions"):
        assert c.execute(f"SELECT count(*) FROM {t}").fetchone()[0] == 0


def test_history_tables_only_take_new_rows(con):
    s = gs.create_skill(con, {"name": "Alpha"})
    a = gs.assess(con, s["id"], 2, "self")
    p = gs.create_project(con, {"name": "P"})
    gs.add_result(con, p["id"], {"metric": "客户数", "value": 1})
    gs.create_goal(con, {"horizon": "long", "title": "G"})
    for sql in (f"UPDATE skill_assessments SET level=7 WHERE id={a['id']}", "DELETE FROM skill_assessments",
                "UPDATE project_results SET value=99", "DELETE FROM project_results",
                "UPDATE growth_changes SET new='x'", "DELETE FROM growth_changes",
                "DELETE FROM growth_goals", "DELETE FROM growth_skills", "DELETE FROM growth_projects"):
        with pytest.raises(sqlite3.IntegrityError):
            con.execute(sql)


def test_goal_edits_are_logged_and_tree_has_no_cycles(con):
    g = gs.create_goal(con, {"horizon": "short", "title": "卖出第一份"})
    child = gs.create_goal(con, {"horizon": "short", "title": "做 3 次访谈", "parent_id": g["id"]})
    gs.update_goal(con, g["id"], {"due_on": "2030-02-01", "priority": 2})
    gs.update_goal(con, g["id"], {"priority": 2})  # unchanged: not logged
    h = gs.history(con, "goal", g["id"])
    assert [(x["action"], x["field"]) for x in h] == [("create", None), ("update", "priority"), ("update", "due_on")] \
        or [(x["action"], x["field"]) for x in h] == [("create", None), ("update", "due_on"), ("update", "priority")]
    with pytest.raises(gs.GrowthDataError):
        gs.update_goal(con, g["id"], {"parent_id": child["id"]})
    with pytest.raises(gs.GrowthDataError):
        gs.update_goal(con, g["id"], {"due_on": "下个月"})
    gs.set_archived(con, "goal", g["id"], True)
    assert [x["id"] for x in gs.list_goals(con)] == [child["id"]]
    assert {x["id"] for x in gs.list_goals(con, archived=True)} == {g["id"], child["id"]}


def test_level_needs_evidence(con):
    s = gs.create_skill(con, {"name": "Marketing"})
    gs.assess(con, s["id"], 3, "self")
    with pytest.raises(gs.GrowthDataError):
        gs.assess(con, s["id"], 4, "self")          # Can Explain needs more than a self-assessment
    with pytest.raises(gs.GrowthDataError):
        gs.assess(con, s["id"], 5, "recall")        # Can Apply needs practice
    with pytest.raises(gs.GrowthDataError):
        gs.assess(con, s["id"], 5, "project")       # ... pointing at a record
    p = gs.create_project(con, {"name": "P"})
    r = gs.add_result(con, p["id"], {"metric": "访谈", "value": 3})
    gs.assess(con, s["id"], 5, "project", evidence_kind="result", evidence_id=r["id"])
    assert gs.skill(con, s["id"])["level"]["name"] == "Can Apply"
    assert [x["level"] for x in gs.list_skills(con)] == [5]


def test_skill_names_and_requires_cycle(con):
    a = gs.create_skill(con, {"name": "Sales"})
    b = gs.create_skill(con, {"name": "Offer"})
    with pytest.raises(gs.GrowthDataError):
        gs.create_skill(con, {"name": "sales"})
    gs.link(con, "skill", a["id"], "skill", b["id"], "requires")
    with pytest.raises(gs.GrowthDataError):
        gs.link(con, "skill", b["id"], "skill", a["id"], "requires")


def test_progress_counts_only_tasks_with_deliverables(con):
    p = gs.create_project(con, {"name": "P", "success_metrics": ["1 个客户"]})
    assert p["progress"]["ratio"] is None             # no tasks: no made-up percentage
    t1 = gs.add_task(con, p["id"], {"title": "访谈"})
    t2 = gs.add_task(con, p["id"], {"title": "定价"})
    gs.update_task(con, t1["id"], {"status": "done"})
    pr = gs.project(con, p["id"])["progress"]
    assert (pr["done"], pr["done_without_deliverable"], pr["ratio"]) == (0, 1, 0)
    gs.update_task(con, t1["id"], {"deliverable": "访谈记录"})
    assert gs.project(con, p["id"])["progress"]["ratio"] == 0.5
    gs.set_deleted(con, "task", t2["id"], True)
    assert gs.project(con, p["id"])["progress"]["ratio"] == 1.0


def test_review_keeps_my_words_apart_and_survives_project_delete(con, tmp_path):
    src = gs.add_article(con, tmp_path, title="假文章", url="https://www.example.com/post?utm=1", text="原文第一段。\n\n第二段。")
    again = gs.add_article(con, tmp_path, title="别的标题", url="http://example.com/post/")
    assert again == {"book_id": src["book_id"], "created": False}   # same link: same source
    assert gs.add_article(con, tmp_path, title="假文章")["created"] is False
    assert con.execute("SELECT source_type, format FROM books WHERE id=?", (src["book_id"],)).fetchone()[:] == ("article", "md")
    r = gs.create_review(con, src["book_id"], {"read_on": "2030-01-05", "domain": "Marketing"})
    n = gs.add_review_note(con, r["id"], "我的总结", "note", title="要点")
    gs.add_review_note(con, r["id"], "我怀疑这一点", "reflection")
    p = gs.create_project(con, {"name": "P"})
    gs.link(con, "review", r["id"], "project", p["id"], "practices")
    gs.set_deleted(con, "project", p["id"], True)
    view = gs.review(con, r["id"])
    assert [x["body"] for x in view["my_notes"]] == ["我的总结"]
    assert [x["body"] for x in view["my_reflections"]] == ["我怀疑这一点"]
    assert view["source"]["source_type"] == "article"
    # the note is an ordinary versioned note: editing keeps the old words
    notes.update(con, n["id"], body="我的总结（改）")
    assert [v["body"] for v in notes.get(con, n["id"])["versions"]] == ["我的总结", "我的总结（改）"]


def test_markdown_import_preview_apply_idempotent(con, tmp_path):
    root = tmp_path / "growth"
    write_md(root)
    plan = gi.preview(con, root)
    assert [(g["horizon"], g["title"], g["due_on"]) for g in plan["goals"]] == [
        ("short", "卖出第一份假产品", "2030-01-31"), ("mid", "找到一条假渠道", None), ("long", "成为假专家", None)]
    assert plan["goals"][0]["done_criteria"] == "过程指标：3 次假访谈\n1 个假渠道"
    sk = {s["name"]: s for s in plan["skills"]}
    assert (sk["Alpha（聚焦 A）"]["level"], sk["Alpha（聚焦 A）"]["focus"]) == (1, "active")   # a range takes the lower end
    assert sk["Alpha（聚焦 A）"]["knowledge"] == ["知识点一", "知识点二"]
    assert sk["Gamma"]["level"] is None
    assert plan["projects"][0]["tasks"] == ["第一步", "第二步"] and plan["projects"][0]["due_on"] == "2030-03-01"
    assert con.execute("SELECT count(*) FROM growth_goals").fetchone()[0] == 0   # preview writes nothing
    out = gi.apply(con, root)
    assert out["created"] == {"goals": 3, "skills": 3, "projects": 1, "assessments": 2, "tasks": 2, "resources": 0}
    beta = next(s for s in gs.list_skills(con) if s["name"] == "Beta")
    assert (beta["level"], beta["level_source"]) == (5, "import")
    assert gi.apply(con, root)["created"] == {"goals": 0, "skills": 0, "projects": 0, "assessments": 0, "tasks": 0, "resources": 0}
    assert (root / "growth-map.md").read_text(encoding="utf-8") == MAP     # the files are only read


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("ENGINE_DATA", str(tmp_path))
    import lengine.api as api
    importlib.reload(api)
    return TestClient(api.app), tmp_path


def test_api_round_trip(client):
    c, tmp = client
    write_md(tmp / "growth")
    assert c.get("/api/growth/import-md").json()["new"]["goals"] == 3
    assert c.post("/api/growth/import-md").json()["created"]["skills"] == 3
    data = c.get("/api/growth/data").json()
    assert len(data["goals"]) == 3 and data["levels"][0] == "Unfamiliar"
    r = c.post("/api/growth/reviews", json={"title": "假文章", "url": "https://example.com/a", "text": "原文", "domain": "Marketing"}).json()
    assert r["source_created"] is True
    assert c.post("/api/growth/reviews", json={"title": "假文章", "url": "https://example.com/a"}).json()["source_created"] is False
    assert c.post(f"/api/growth/reviews/{r['id']}/notes", json={"body": "我的笔记"}).status_code == 200
    assert c.post(f"/api/growth/reviews/{r['id']}/notes", json={"body": "  "}).status_code == 422
    skill = data["skills"][0]["id"]
    link = c.post("/api/growth/links", json={"a_kind": "review", "a_id": r["id"], "b_kind": "skill", "b_id": skill}).json()
    assert c.get(f"/api/growth/reviews/{r['id']}").json()["links"][0]["kind"] == "skill"
    assert c.post(f"/api/growth/links/{link['id']}/delete").json() == {"ok": True}
    assert c.post(f"/api/growth/skills/{skill}/assess", json={"level": 6, "evidence_type": "self"}).status_code == 422
    g = data["goals"][0]["id"]
    assert c.patch(f"/api/growth/goals/{g}", json={"title": "新名字"}).json()["title"] == "新名字"
    assert [h["field"] for h in c.get(f"/api/growth/goal/{g}/history").json()][-1] == "title"
    assert c.post(f"/api/growth/goal/{g}/delete", json={"on": True}).json()["deleted_at"]
    assert c.patch("/api/growth/goals/999", json={"title": "x"}).status_code == 404
    assert c.post("/api/growth/goal/1/archive", json={"on": True}).status_code == 200
    # an archived goal leaves the page's data unless asked for
    live = c.get("/api/growth/data").json()["goals"][0]["id"]
    assert c.post(f"/api/growth/goal/{live}/archive", json={"on": True}).json()["archived_at"]
    assert live not in [x["id"] for x in c.get("/api/growth/data").json()["goals"]]
    assert live in [x["id"] for x in c.get("/api/growth/data?archived=true").json()["goals"]]
    assert c.post("/api/growth/review/1/archive", json={"on": True}).status_code == 422


def test_inputs_are_checked_before_anything_is_written(con, tmp_path):
    g = gs.create_goal(con, {"horizon": "short", "title": "G"})
    with pytest.raises(gs.GrowthDataError):
        gs.update_goal(con, g["id"], {"parent_id": str(g["id"])})   # "3" is the same row as 3
    assert gs.update_goal(con, g["id"], {"priority": 2.0})["priority"] == 2
    for bad in ("abc", [1], True, 1.5, 10 ** 30):
        with pytest.raises(gs.GrowthDataError):
            gs.update_goal(con, g["id"], {"priority": bad})
    p = gs.create_project(con, {"name": "P"})
    with pytest.raises(gs.GrowthDataError):
        gs.add_task(con, p["id"], {"title": "t", "sort": "x"})
    # a skill restored while its name is taken: a clear refusal, both stay as they are
    old = gs.create_skill(con, {"name": "Copy"})
    gs.set_deleted(con, "skill", old["id"], True)
    gs.create_skill(con, {"name": "copy"})
    with pytest.raises(gs.GrowthDataError):
        gs.set_deleted(con, "skill", old["id"], False)
    # a deleted record is not linkable
    with pytest.raises(gs.GrowthDataError):
        gs.link(con, "skill", old["id"], "project", p["id"], "practices")
    # a long title is refused before the note exists
    r = gs.create_review(con, gs.add_article(con, tmp_path, title="A", text="x")["book_id"])
    before = con.execute("SELECT count(*) FROM notes").fetchone()[0]
    with pytest.raises(gs.GrowthDataError):
        gs.add_review_note(con, r["id"], "正文", "note", title="长" * 300)
    assert con.execute("SELECT count(*) FROM notes").fetchone()[0] == before


def test_sources_are_matched_carefully(con, tmp_path):
    con.execute("INSERT INTO books(id,title,source_type,external_url) VALUES (50,'同名','book','file:///C:/x.pdf')")
    con.execute("INSERT INTO books(id,title,source_type) VALUES (51,'Hooked','book')")
    con.commit()
    # a stored link that is not http does not break the search; a book is never matched by title
    assert gs.add_article(con, tmp_path, title="Hooked", url="https://example.com/hooked")["created"] is True
    assert gs.add_article(con, tmp_path, title="Hooked")["book_id"] != 51   # the article above, not the book
    # a new link with the title of an earlier article is a different article
    a = gs.add_article(con, tmp_path, title="Same", url="https://a.example/1")
    assert gs.add_article(con, tmp_path, title="Same", url="https://b.example/2")["book_id"] != a["book_id"]
    # saved first without a link, then with one: still the same article
    b = gs.add_article(con, tmp_path, title="Later", text="x")
    assert gs.add_article(con, tmp_path, title="Later", url="https://c.example/3")["book_id"] == b["book_id"]
    with pytest.raises(gs.GrowthDataError):
        gs.add_article(con, tmp_path, title="x", url="ftp://nope")


def test_merge_and_delete_keep_reviews(con, tmp_path):
    from lengine import shelf
    con.execute("INSERT INTO books(id,title) VALUES (60,'目标'),(61,'来源')")
    con.commit()
    r = gs.create_review(con, 61, {"domain": "Marketing"})
    s = gs.create_skill(con, {"name": "S"})
    gs.link(con, "book", 61, "skill", s["id"], "related")
    shelf.merge_books(con, 60, [61])
    assert gs.review(con, r["id"])["book_id"] == 60
    assert [(l["kind"], l["ref_id"]) for l in gs.links_of(con, "skill", s["id"])] == [("book", 60)]


def test_import_keeps_same_named_rows_apart(con, tmp_path):
    root = tmp_path / "growth"
    write_md(root)
    (root / "growth-map.md").write_text(MAP.replace("**中期", "**近期（第二条）**：再卖一份假产品。\n**中期"), encoding="utf-8")
    (root / "capabilities.md").write_text(CAPS + "| Alpha（聚焦 B） | 候选 | Learning | — | — |\n| Beta | 候选 | Learning | — | — |\n",
                                          encoding="utf-8")
    out = gi.apply(con, root)
    assert out["created"]["goals"] == 4 and out["created"]["skills"] == 4    # the repeated Beta row counts once
    assert gi.apply(con, root)["created"]["goals"] == 0
    text = (root / "growth-map.md").read_text(encoding="utf-8")   # a goal put in front: only that one is new
    (root / "growth-map.md").write_text(text.replace("**近期（到", "**近期**：最前面的新目标。\n**近期（到"), encoding="utf-8")
    assert gi.apply(con, root)["created"]["goals"] == 1
    alpha = {s["name"]: s["knowledge"] for s in gi.preview(con, root)["skills"]}
    assert alpha["Alpha（聚焦 A）"] == [] and alpha["Alpha（聚焦 B）"] == []   # 「### Alpha」 could mean either: left out


def test_api_bad_date_leaves_no_article(client):
    c, _ = client
    before = c.get("/api/growth/reviews").json()
    assert c.post("/api/growth/reviews", json={"title": "新文章", "text": "x", "read_on": "昨天"}).status_code == 422
    assert c.post("/api/growth/reviews", json={"title": "新文章", "text": "x"}).json()["source_created"] is True
    assert len(c.get("/api/growth/reviews").json()) == len(before) + 1


RESOURCES = """# 资源库：Alpha（聚焦假渠道）
更新：2030-01-01

## Essential（按顺序学）
1. **“假文章”** ｜ 假作者（假机构）｜ 免费文章，约 15 分钟
 - 核心：一句假话。
 - 链接：[example.com/a](https://example.com/a)（搜索确认）
2. **《假书》** ｜ 另一位假作者 ｜ 书
 - 证据：[书评](https://example.com/b)、[再一次](https://example.com/b)

## Deep-Dive（以后再看）
- **假研究** ｜ 假教授 ｜ 一段很长的说明。里面有句号，所以不是形式。
- 假访谈，看他们怎么做：[第一篇](https://example.com/c)、[第二篇](https://example.com/d)

## Practical
- 假表格：每周填一次（示例）。

## Case Studies
- **假公司** 客户案例：看他们怎么讲。[案例页](https://example.com/e)
- 对比 [甲：乙 vs 丙](https://example.com/f)：看评论。

## 随手记
- 这一节不是资源分类，不导入
"""


def test_resources_import_keeps_words_and_is_idempotent(con, tmp_path):
    root = tmp_path / "growth"
    write_md(root)
    (root / "resources").mkdir()
    (root / "resources" / "alpha.md").write_text(RESOURCES, encoding="utf-8")
    (root / "resources" / "README.md").write_text("# 资源库\n- **不是资源** ｜ 谁", encoding="utf-8")
    plan = gi.preview(con, root)
    got = [(r["tier"], r["title"], r["author"], r["format"], len(r["links"])) for r in plan["resources"]]
    assert got == [
        ("essential", "假文章", "假作者（假机构）", "免费文章，约 15 分钟", 1),
        ("essential", "《假书》", "另一位假作者", "书", 1),                 # the same link twice counts once
        ("deep", "假研究", "假教授", None, 0),                              # a sentence is not a format
        ("deep", "假访谈，看他们怎么做", None, None, 2),
        ("practical", "假表格", None, None, 0),
        ("case", "假公司", None, None, 1),                                  # no ｜ after the bold name: no author
        ("case", "对比 甲：乙 vs 丙", None, None, 1),                        # a colon inside a link's text is kept
    ]
    assert plan["resources"][0]["body"] == "核心：一句假话。\n链接：[example.com/a](https://example.com/a)（搜索确认）"
    assert plan["resources"][2]["body"] == "一段很长的说明。里面有句号，所以不是形式。"
    assert all(r["skill_found"] for r in plan["resources"])                 # Alpha（聚焦 A） is about to be created
    assert plan["new"]["resources"] == 7 and "resources/ 资源清单" not in plan["not_converted"]
    assert con.execute("SELECT count(*) FROM growth_resources").fetchone()[0] == 0   # preview writes nothing
    assert gi.apply(con, root)["created"]["resources"] == 7
    alpha = next(s for s in gs.list_skills(con) if s["name"].startswith("Alpha"))
    rows_ = gs.list_resources(con)
    assert {r["skill_id"] for r in rows_} == {alpha["id"]} and [r["tier"] for r in rows_][:2] == ["essential", "essential"]
    assert rows_[0]["links"] == [{"title": "example.com/a", "url": "https://example.com/a"}] and rows_[0]["status"] == "todo"
    # the learner's own change survives a second import, and nothing is made twice
    gs.update_resource(con, rows_[0]["id"], {"status": "done"})
    again = gi.apply(con, root)
    assert again["created"]["resources"] == 0 and again["new"]["resources"] == 0
    assert gs.list_resources(con)[0]["status"] == "done" and len(gs.list_resources(con)) == 7
    assert (root / "resources" / "alpha.md").read_text(encoding="utf-8") == RESOURCES


def test_resource_rules(con):
    sk = gs.create_skill(con, {"name": "Alpha"})
    r = gs.create_resource(con, {"title": "一本书", "skill_id": sk["id"], "links": [{"title": "", "url": "https://example.com/x"}]})
    assert (r["tier"], r["status"], r["links"]) == ("essential", "todo", [{"title": "https://example.com/x", "url": "https://example.com/x"}])
    for bad in ({"title": ""}, {"title": "x", "tier": "nope"}, {"title": "x", "status": "read"}, {"title": "x", "skill_id": 999},
                {"title": "x", "links": [{"url": "javascript:alert(1)"}]}):
        with pytest.raises(gs.GrowthDataError):
            gs.create_resource(con, bad)
    gs.update_resource(con, r["id"], {"status": "doing"})
    assert [(h["action"], h["field"], h["new"]) for h in gs.history(con, "resource", r["id"])] == [("create", None, "一本书"), ("update", "status", "doing")]
    with pytest.raises(sqlite3.IntegrityError):
        con.execute("DELETE FROM growth_resources WHERE id=?", (r["id"],))
    gs.set_archived(con, "resource", r["id"], True)
    assert gs.list_resources(con) == [] and len(gs.list_resources(con, archived=True)) == 1
    gs.set_deleted(con, "resource", r["id"], True)
    assert gs.list_resources(con, archived=True) == []
    assert gs.skill(con, sk["id"])["name"] == "Alpha"                       # the skill is untouched


def test_resource_api(client):
    c, _ = client
    sid = c.post("/api/growth/skills", json={"name": "Alpha"}).json()["id"]
    r = c.post("/api/growth/resources", json={"title": "一篇文章", "skill_id": sid, "tier": "deep"})
    assert r.status_code == 200 and r.json()["tier"] == "deep"
    rid = r.json()["id"]
    assert c.patch(f"/api/growth/resources/{rid}", json={"status": "done"}).json()["status"] == "done"
    assert c.patch(f"/api/growth/resources/{rid}", json={"status": "x"}).status_code == 422
    snap = c.get("/api/growth/data").json()
    assert [x["title"] for x in snap["resources"]] == ["一篇文章"] and snap["tiers"]["essential"] == "必读"
    assert len(c.get(f"/api/growth/resource/{rid}/history").json()) == 2
    assert c.post(f"/api/growth/resource/{rid}/archive", json={"on": True}).status_code == 200
    assert c.get("/api/growth/data").json()["resources"] == []


def test_resources_import_survives_odd_markdown(con, tmp_path):
    root = tmp_path / "growth"
    (root / "resources").mkdir(parents=True)
    (root / "resources" / "odd.md").write_text(
        "#\n\n## Essential\n- \n- **“”** ｜ 谁\n- 练习：每周写一篇\n- 练习：做一次复盘\n- 练习：每周写一篇\n"
        "- 看 [条目](https://example.com/wiki/A_(b)) 的说明\n\n---\n| 不是 | 资源 |\n", encoding="utf-8")
    plan = gi.preview(con, root)
    assert [r["title"] for r in plan["resources"]] == ["练习", "练习", "看 条目 的说明"]      # empty ones skipped, an exact repeat once
    assert len({r["source_ref"] for r in plan["resources"]}) == 3
    assert plan["resources"][2]["links"] == [{"title": "条目", "url": "https://example.com/wiki/A_(b)"}]
    assert plan["resources"][2]["body"].endswith("的说明") and not plan["resources"][0]["skill_found"]
    assert gi.apply(con, root)["created"]["resources"] == 3 and gi.apply(con, root)["created"]["resources"] == 0
    assert {r["skill_id"] for r in gs.list_resources(con)} == {None}


def test_journal_and_weekly_entries(con):
    g = gs.create_goal(con, {"horizon": "short", "title": "假目标"})
    j = gs.add_journal(con, "今天的一个判断", title="判断", tags=["决策"])
    gs.add_journal(con, "100%_不是通配符")
    w = gs.add_journal(con, "这周学到的", title="2030-01-07", kind="weekly")           # a Monday
    for bad in ("2030-01-08", None, "下周"):                                            # not a Monday, missing, not a date
        with pytest.raises(gs.GrowthDataError):
            gs.add_journal(con, "x", title=bad, kind="weekly")
    gs.link(con, "note", j["id"], "goal", g["id"])
    rows_ = gs.list_journal(con)
    assert [n["body"] for n in rows_] == ["100%_不是通配符", "今天的一个判断"]             # newest first, weekly kept apart
    assert rows_[1]["links"][0]["title"] == "假目标" and rows_[1]["tags"] == ["决策"]
    assert [n["id"] for n in gs.list_journal(con, q="判断")] == [j["id"]]
    assert len(gs.list_journal(con, q="%")) == 1 and gs.list_journal(con, q="_不") != []   # % and _ are searched as written
    assert gs.list_journal(con, tag="决策")[0]["id"] == j["id"] and gs.list_journal(con, tag="没有") == []
    assert [n["title"] for n in gs.list_journal(con, "weekly")] == ["2030-01-07"]
    notes.update(con, w["id"], body="这周学到的，改过")                                   # an edit keeps the earlier words
    assert [v["body"] for v in notes.get(con, w["id"])["versions"]] == ["这周学到的", "这周学到的，改过"]
    notes.set_deleted(con, j["id"], True)
    assert len(gs.list_journal(con)) == 1
    assert gs.list_goals(con)[0]["title"] == "假目标"                                   # deleting an entry leaves the goal


def test_week_evidence_counts_only_real_rows(con, tmp_path):
    empty = gs.week_evidence(con, "2030-01-07")
    assert (empty["end"], empty["reviews"], empty["tasks"], empty["notes"], empty["journal"]) == ("2030-01-14", [], [], 0, 0)
    with pytest.raises(gs.GrowthDataError):
        gs.week_evidence(con, "2030-01-09")
    book = gs.add_article(con, tmp_path, title="假文章", text="正文")["book_id"]
    r = gs.create_review(con, book, {"read_on": "2030-01-08"})
    gs.create_review(con, book, {"read_on": "2030-01-20"})                             # another week
    gs.add_review_note(con, r["id"], "笔记")
    gs.add_review_note(con, r["id"], "思考", kind="reflection")
    p = gs.create_project(con, {"name": "假项目"})
    t = gs.add_task(con, p["id"], {"title": "做完的"})
    gs.update_task(con, t["id"], {"status": "done", "deliverable": "一页纸"})
    gs.add_result(con, p["id"], {"metric": "假客户", "value": 1, "recorded_on": "2030-01-09"})
    sk = gs.create_skill(con, {"name": "Alpha"})
    gs.assess(con, sk["id"], 2, "self", assessed_on="2030-01-10")
    con.execute("INSERT INTO skill_assessments(skill_id, level, evidence_type, source, assessed_on) VALUES (?,1,'self','import','2030-01-10')", (sk["id"],))
    con.execute("UPDATE project_tasks SET done_at='2030-01-11'")
    con.execute("UPDATE notes SET created_at='2030-01-13 23:30:00'")                    # Sunday night UTC
    ev = gs.week_evidence(con, "2030-01-07")
    assert [x["source_title"] for x in ev["reviews"]] == ["假文章"] and (ev["notes"], ev["reflections"]) == (1, 1)
    assert [(x["title"], x["project"]) for x in ev["tasks"]] == [("做完的", "假项目")]
    assert [x["metric"] for x in ev["results"]] == ["假客户"]
    assert [(x["skill"], x["level_name"]) for x in ev["assessments"]] == [("Alpha", "Learning")]   # the imported one is not this week's work
    later = gs.week_evidence(con, "2030-01-07", tz_minutes=60)                          # an hour east it is already Monday
    assert (later["notes"], later["reflections"]) == (0, 0)
    assert gs.week_evidence(con, "2030-01-14", tz_minutes=60)["notes"] == 1


def test_journal_api(client):
    c, _ = client
    assert c.post("/api/growth/journal", json={"body": "一条日志", "tags": ["a"]}).status_code == 200
    assert c.post("/api/growth/journal", json={"body": "周", "kind": "weekly", "title": "2030-01-08"}).status_code == 422
    assert [n["body"] for n in c.get("/api/growth/journal").json()] == ["一条日志"]
    assert c.get("/api/growth/journal?kind=x").status_code == 422
    assert c.get("/api/growth/week?start=2030-01-07&tz=-420").json()["journal"] == 0
    assert c.get("/api/growth/week?start=2030-01-08").status_code == 422


def test_task_done_day_is_the_learners_own_day(con):
    """The container's clock is UTC: a task finished at 6 PM in Vancouver used to be dated tomorrow. The page now
    sends its own date, which may be the server's day or one day either side, nothing further."""
    from datetime import date, timedelta
    p = gs.create_project(con, {"name": "假项目"})
    server = gs.server_day()
    for offset in (-1, 0, 1):
        t = gs.add_task(con, p["id"], {"title": f"任务{offset}"})
        local = (server + timedelta(days=offset)).isoformat()
        assert gs.update_task(con, t["id"], {"status": "done", "done_on": local})["done_at"] == local
    t = gs.add_task(con, p["id"], {"title": "没带日期"})
    assert gs.update_task(con, t["id"], {"status": "done"})["done_at"] == server.isoformat()   # old pages still work
    for bad in ((server - timedelta(days=2)).isoformat(), "明天"):
        t = gs.add_task(con, p["id"], {"title": f"坏日期{bad}"})
        with pytest.raises(gs.GrowthDataError):
            gs.update_task(con, t["id"], {"status": "done", "done_on": bad})
    # already done: marking it done again keeps the first day; reopening clears it
    t = gs.add_task(con, p["id"], {"title": "再标一次"})
    first = (server - timedelta(days=1)).isoformat()
    gs.update_task(con, t["id"], {"status": "done", "done_on": first})
    assert gs.update_task(con, t["id"], {"status": "done", "done_on": server.isoformat()})["done_at"] == first
    assert gs.update_task(con, t["id"], {"status": "todo"})["done_at"] is None


def test_skill_gaps_follow_the_records(con, tmp_path):
    assert gs.skill_gaps(con) == []
    a = gs.create_skill(con, {"name": "Alpha", "focus": "next"})
    b = gs.create_skill(con, {"name": "Beta", "focus": "active"})
    gs.create_skill(con, {"name": "Gamma", "focus": "paused"})                        # not in focus: not listed
    g = gs.skill_gaps(con)
    assert [x["name"] for x in g] == ["Beta", "Alpha"]                               # active first
    assert [x["code"] for x in g[0]["gaps"]] == ["unassessed", "no_resources", "no_reading", "no_project"]
    assert g[0]["next_resource"] is None
    gs.assess(con, b["id"], 2, "self")
    r1 = gs.create_resource(con, {"title": "必读一", "skill_id": b["id"], "tier": "essential", "sort": 0})
    r2 = gs.create_resource(con, {"title": "必读二", "skill_id": b["id"], "tier": "essential", "sort": 1})
    gs.create_resource(con, {"title": "深入", "skill_id": b["id"], "tier": "deep"})
    g = gs.skill_gaps(con)[0]
    assert [x["code"] for x in g["gaps"]] == ["self_only", "essential_unread", "no_reading", "no_project"]
    assert g["gaps"][1]["text"] == "必读资源读完 0/2" and g["next_resource"]["title"] == "必读一"
    gs.update_resource(con, r2["id"], {"status": "doing"})                           # what is being studied comes first
    assert gs.skill_gaps(con)[0]["next_resource"]["title"] == "必读二"
    gs.update_resource(con, r1["id"], {"status": "done"})
    gs.update_resource(con, r2["id"], {"status": "done"})
    rv = gs.create_review(con, gs.add_article(con, tmp_path, title="假文章", text="正文")["book_id"])
    gs.link(con, "review", rv["id"], "skill", b["id"])
    p = gs.create_project(con, {"name": "假项目"})
    gs.link(con, "project", p["id"], "skill", b["id"], type="practices")
    gs.assess(con, b["id"], 3, "exercise")
    g = gs.skill_gaps(con)[0]
    assert g["gaps"] == [] and g["next_resource"]["title"] == "深入" and g["resources"] == {"total": 3, "done": 2}
    assert (g["readings"], g["projects"]) == (1, 1)
    assert gs.skill_gaps(con) == gs.skill_gaps(con) and gs.snapshot(con)["gaps"][0]["name"] == "Beta"
    assert gs.skill(con, a["id"])["level"] is None                                   # reading the gaps writes nothing
    gs.set_deleted(con, "review", rv["id"], True)                                     # a deleted or archived record is no evidence
    gs.set_archived(con, "project", p["id"], True)
    g = gs.skill_gaps(con)[0]
    assert [x["code"] for x in g["gaps"]] == ["no_reading", "no_project"] and (g["readings"], g["projects"]) == (0, 0)
    gs.set_deleted(con, "review", rv["id"], False)
    gs.set_archived(con, "project", p["id"], False)
    gs.assess(con, b["id"], 3, "self")                                               # the latest assessment is what counts
    assert [x["code"] for x in gs.skill_gaps(con)[0]["gaps"]] == ["self_only"]
    gs.create_resource(con, {"title": "只有深入", "skill_id": a["id"], "tier": "deep"})
    assert "no_essential" in [x["code"] for x in gs.skill_gaps(con)[1]["gaps"]]
