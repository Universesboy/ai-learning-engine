"""Learning insights, computed from the learner's own answers only.

Each section says how much data it needs and shows "还需要 N 次答题" instead of a made-up curve when the
data is not there yet.

- overview: concept states and the average level of each dimension;
- retention: share of answers still right, by days since the previous answer on the same concept and
  dimension (a measured forgetting curve, not the model's prediction);
- weakness: weakest dimensions, common error types, weakest concepts;
- cross-book: verified links between books, and the ones touching concepts the learner has studied;
- dimension trend: average level of each dimension at the end of each week (no decay replay);
- next actions: a short, ranked list of what to do next, each with the evidence behind it.
"""
from __future__ import annotations

import sqlite3
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

from . import daily, feedback, mastery, practice, profile, relations
from .db import rows

RETENTION_BUCKETS = [(0, 1, "当天"), (1, 3, "1–3 天"), (3, 7, "3–7 天"), (7, 14, "1–2 周"), (14, 30, "2–4 周"), (30, 10**6, "1 个月以上")]
MIN_BUCKET = 5          # answers per bucket before its rate is shown
MIN_RETENTION = 15      # repeat answers before the curve is drawn at all
MIN_WEEKS = 2           # weeks with answers before the trend is drawn
WEAK_DIM = 60
ERROR_ADVICE = {
    "cannot_transfer": "多做应用题：先说出这道题和书里哪个例子相像，再动手。",
    "misconception": "先把容易混淆的说法并排写出来，指出差别在哪一句。",
    "incomplete": "答题前先列要点，答完对照要点检查有没有漏。",
    "forgot_fact": "这类知识点用记忆题多练几次，间隔会自动拉长。",
    "copied_text": "解释题用自己的话讲，想象讲给没读过这本书的朋友听。",
    "misread_question": "答题前先用一句话复述题目问的是什么。",
    "calculation": "算完用另一种方法验算一次。",
}


def _parse(ts: str) -> datetime:
    return datetime.fromisoformat(ts.replace(" ", "T")).replace(tzinfo=timezone.utc)


def retention(con: sqlite3.Connection) -> dict:
    last: dict[tuple, datetime] = {}
    buckets: dict[int, list[float]] = defaultdict(list)
    for r in con.execute("SELECT a.concept_id, COALESCE(a.dim, q.dim, q.level) dim, a.score, a.created_at "
                         f"FROM attempts a JOIN questions q ON q.id=a.question_id WHERE a.question_id NOT IN {feedback.WRONG} "
                         "ORDER BY a.created_at, a.id"):
        key = (r["concept_id"], r["dim"])
        t = _parse(r["created_at"])
        if key in last:
            gap = (t - last[key]).total_seconds() / 86400
            i = next(k for k, (lo, hi, _) in enumerate(RETENTION_BUCKETS) if lo <= gap < hi)
            buckets[i].append(1.0 if r["score"] >= 0.7 else 0.0)
        last[key] = t
    total = sum(len(v) for v in buckets.values())
    points = [{"label": lab, "n": len(buckets[i]),
               "rate": round(sum(buckets[i]) / len(buckets[i]), 3) if len(buckets[i]) >= MIN_BUCKET else None}
              for i, (_, _, lab) in enumerate(RETENTION_BUCKETS)]
    return {"total": total, "needed": max(0, MIN_RETENTION - total), "ready": total >= MIN_RETENTION,
            "min_bucket": MIN_BUCKET, "points": points}


def dimension_trend(con: sqlite3.Connection, weeks: int = 12, now: datetime | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    days = [r[0] for r in con.execute("SELECT DISTINCT date(created_at) FROM attempts ORDER BY 1")]
    week_ends = sorted({(datetime.fromisoformat(d) + timedelta(days=6 - datetime.fromisoformat(d).weekday())).date()
                        for d in days})[-weeks:]
    out = []
    for we in week_ends:
        until = (datetime.combine(we, datetime.min.time()) + timedelta(days=1)).strftime("%Y-%m-%d")
        ev = practice.evidence(con, None, until)
        prog = {cid: mastery.concept_status(e) for cid, e in ev.items()}
        lv = profile.dimension_levels(prog)
        out.append({"week": we.isoformat(), **{d: lv[d]["avg"] for d in mastery.DIMS}})
    return {"ready": len(out) >= MIN_WEEKS, "needed_weeks": max(0, MIN_WEEKS - len(out)), "points": out}


def overview(con: sqlite3.Connection, progress: dict[int, dict]) -> dict:
    total = con.execute("SELECT count(*) FROM concepts").fetchone()[0]
    counts = Counter(p["status"] for p in progress.values())
    counts["not_started"] = total - len(progress)
    attempts = con.execute("SELECT count(*) FROM attempts").fetchone()[0]
    return {"concepts": total, "practised": len(progress), "attempts": attempts, "status_counts": dict(counts),
            "mastered": counts.get("mastered", 0), "dimensions": profile.dimension_levels(progress)}


def weakness(con: sqlite3.Connection, progress: dict[int, dict]) -> dict:
    names = {r["id"]: r for r in rows(con.execute("SELECT c.id, c.name, b.title book FROM concepts c JOIN books b ON b.id=c.book_id"))}
    weakest = []
    for cid, p in sorted(progress.items(), key=lambda kv: kv[1]["mastery"]):
        if p["status"] == "mastered" or cid not in names:
            continue
        practised = [d for d in mastery.DIMS if p["dims"][d]["n"]]
        dim = min(practised, key=lambda d: p["dims"][d]["level"]) if practised else None
        weakest.append({"id": cid, "name": names[cid]["name"], "book": names[cid]["book"], "status": p["status"],
                        "mastery": p["mastery"], "weakest_dim": dim})
        if len(weakest) >= 6:
            break
    return {"dimensions": profile.dimension_levels(progress), "errors": profile.common_errors(con),
            "concepts": weakest, "pairs": profile.confusable_pairs(con, progress, limit=5)}


def cross_book(con: sqlite3.Connection, progress: dict[int, dict]) -> dict:
    st = relations.stats(con)
    pairs = Counter()
    touched = []
    for r in rows(con.execute(
            "SELECT r.id, r.type, r.source_id, r.target_id, s.name sn, t.name tn, sb.title sbook, tb.title tbook, r.confidence "
            "FROM relations r JOIN concepts s ON s.id=r.source_id JOIN concepts t ON t.id=r.target_id "
            "JOIN books sb ON sb.id=s.book_id JOIN books tb ON tb.id=t.book_id WHERE s.book_id != t.book_id "
            "ORDER BY r.confidence DESC")):
        pairs[tuple(sorted((r["sbook"], r["tbook"])))] += 1
        if (r["source_id"] in progress or r["target_id"] in progress) and len(touched) < 6:
            touched.append({"type": r["type"], "label": relations.TYPES.get(r["type"], r["type"]),
                            "a": r["sn"], "a_book": r["sbook"], "a_id": r["source_id"],
                            "b": r["tn"], "b_book": r["tbook"], "b_id": r["target_id"]})
    return {"total": st["total"], "cross_book": st["cross_book"], "by_type": st["by_type"],
            "book_pairs": [{"a": a, "b": b, "n": n} for (a, b), n in pairs.most_common(6)], "studied": touched}


def next_actions(con: sqlite3.Connection, progress: dict[int, dict], now: datetime | None = None) -> list[dict]:
    """Ranked: weakest dimension, missing prerequisites, due reviews, records to look back at, confusable pairs,
    error habits. Never empty: with nothing pressing it offers new concepts, or says why there is nothing to do."""
    from . import teacher
    out: list[dict] = []
    if not progress:
        return [{"kind": "start", "title": "从知识库选一章开始学", "why": "还没有答题记录，先学一个知识点并做一轮五维练习。",
                 "link": "/library"}]
    dims = profile.dimension_levels(progress)
    scored = {d: v for d, v in dims.items() if v["avg"] is not None and v["concepts"] >= 2}
    if scored:
        d = min(scored, key=lambda k: scored[k]["avg"])
        if scored[d]["avg"] < WEAK_DIM:
            targets = sorted(((cid, p) for cid, p in progress.items() if p["dims"][d]["n"]),
                             key=lambda kv: kv[1]["dims"][d]["level"])[:3]
            names = {r[0]: r[1] for r in con.execute(
                f"SELECT id, name FROM concepts WHERE id IN ({','.join('?' * len(targets))})", [t[0] for t in targets])} if targets else {}
            out.append({"kind": "dimension", "dim": d, "title": f"加练{mastery.DIM_LABEL[d]}",
                        "why": f"{mastery.DIM_LABEL[d]}是你最弱的维度，{scored[d]['concepts']} 个知识点平均 {round(scored[d]['avg'])} 分。",
                        "targets": [{"id": cid, "name": names.get(cid, "")} for cid, _ in targets],
                        "link": f"/concept/{targets[0][0]}?practice={d}" if targets else "/review"})
    gaps: dict[int, dict] = {}
    for cid, p in progress.items():
        if p["status"] == "mastered":
            continue
        for pre in teacher.prerequisites(con, cid, progress):
            if pre["gap"] and pre["status"] == "not_started" and pre["id"] not in gaps:
                gaps[pre["id"]] = {**pre, "for": cid}
    if gaps:
        g = next(iter(gaps.values()))
        name = con.execute("SELECT name FROM concepts WHERE id=?", (g["for"],)).fetchone()[0]
        out.append({"kind": "prerequisite", "title": f"先学前置：{g['name']}",
                    "why": f"它是「{name}」的前置知识，你还没学过。" + (f"另有 {len(gaps) - 1} 个前置也没学。" if len(gaps) > 1 else ""),
                    "link": f"/concept/{g['id']}"})
    t = daily.today(con, now)
    if t["queue"] and t["remaining"]:
        out.append({"kind": "review", "title": f"复习 {len(t['queue'])} 个知识点",
                    "why": f"到期了、分数掉到 60 以下，或者该测下一个维度了。今天还能做 {t['remaining']} 题。", "link": "/review"})
    elif t["records"] and t["remaining"]:
        out.append({"kind": "records", "title": f"回顾你记下的 {len(t['records'])} 条内容",
                    "why": "你的划线、想法和疑问，隔一段时间再看一次，写下现在的看法。不用 AI。", "link": "/review"})
    pairs = profile.confusable_pairs(con, progress, limit=1)
    if pairs:
        p = pairs[0]
        out.append({"kind": "pair", "title": f"对比学习：{p['a_name']} 和 {p['b_name']}",
                    "why": f"两者相似（{p['evidence']}）。把它们的区别讲清楚，比各练一遍更有效。", "link": f"/concept/{p['a']}"})
    errs = [e for e in profile.common_errors(con, 3) if e["count"] >= 3 and e["type"] in ERROR_ADVICE]
    if errs:
        e = errs[0]
        out.append({"kind": "habit", "title": f"改掉一个习惯：{e['label']}", "why": f"出现了 {e['count']} 次。{ERROR_ADVICE[e['type']]}",
                    "link": "/review"})
    if not out:
        fresh = daily.warmup(con) if t["remaining"] else []
        if fresh:
            out.append({"kind": "warmup", "title": f"热身 {len(fresh)} 个新知识点",
                        "why": f"今天没有要复习的。从「{fresh[0]['name']}」开始，每个看一眼要点再答一题，做过的明天接着测下一个维度。",
                        "link": "/review"})
        else:
            out.append({"kind": "rest", "title": "今天不用再做题", "link": None,
                        "why": "所有知识点都练过了，也没有到期的，到期会自动回来。" if t["remaining"]
                        else f"今天的 {t['limit']} 题已经做满，明天继续。"})
    return out[:5]


def build(con: sqlite3.Connection, now: datetime | None = None) -> dict:
    progress = profile.all_progress(con, now)
    return {"overview": overview(con, progress), "retention": retention(con), "weakness": weakness(con, progress),
            "cross_book": cross_book(con, progress), "trend": dimension_trend(con, now=now),
            "actions": next_actions(con, progress, now), "profile": profile.build(con, now, progress)}
