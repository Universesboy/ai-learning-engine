"""Five-dimension mastery.

Each concept is scored on five dimensions, each from its own evidence:
  understand  理解  why it holds, what problem it solves
  recall      记忆  produce it from memory, no hints
  explain     解释  say it in your own words to a beginner (copying the book is marked down)
  reason      推导  what changes if a condition changes; assumptions and limits
  apply       应用  use it on a new case

Evidence score (0-100) per dimension: a recency-weighted mean of answer scores, where harder questions
count more and a correct answer given with low confidence counts a little less. Thin evidence is capped
(one answer at most 50, two at most 80), and easy questions alone never pass 75, so a lucky answer cannot
"master" anything. The low-confidence cap is ported from DeepTutor `deeptutor/learning/mastery.py`
(Apache-2.0, Copyright HKUDS).

Shown score = evidence score x the dimension card's current recall probability (FSRS), so a dimension
not practised for a long time decays on its own and comes back into review.
"""
from __future__ import annotations

DIMS = ("understand", "recall", "explain", "reason", "apply")
DIM_LABEL = {"understand": "理解", "recall": "记忆", "explain": "解释", "reason": "推导", "apply": "应用"}
# old three-level questions map onto dimensions
LEVEL_TO_DIM = {"recall": "recall", "understand": "understand", "apply": "apply"}

_RECENCY_WEIGHTS = (0.5, 0.7, 0.85, 0.95, 1.0)
_CONFIDENCE_CAP = {1: 0.5, 2: 0.8}
_DIFFICULTY_WEIGHT = {1: 0.6, 2: 1.0, 3: 1.4}
EASY_ONLY_CAP = 0.75
MASTERED = 80       # every dimension at least this (shown score) = mastered
WEAK = 60           # below this a dimension is the one to practise


def compute_mastery(correctness: list[float]) -> float:
    """Recency-weighted accuracy with the low-confidence cap (kept for older callers)."""
    return evidence_score([(c, 2, None) for c in correctness]) / 100


def evidence_score(evidence: list[tuple[float, int | None, int | None]], capped: bool = True) -> float:
    """evidence: (score 0..1, difficulty 1..3, confidence 1..3 or None), oldest first. Returns 0..100.
    capped=False leaves out the thin-evidence caps: how well the answers went, not how sure we are."""
    if not evidence:
        return 0.0
    recent = evidence[-len(_RECENCY_WEIGHTS):]
    rec_w = _RECENCY_WEIGHTS[-len(recent):]
    num = den = 0.0
    for (score, diff, conf), rw in zip(recent, rec_w):
        s = max(0.0, min(1.0, float(score)))
        if conf == 1 and s >= 0.7:   # right but unsure: not yet reliable
            s *= 0.85
        w = rw * _DIFFICULTY_WEIGHT.get(diff or 2, 1.0)
        num += w * s
        den += w
    value = num / den
    if not capped:
        return round(value * 100, 1)
    value = min(value, _CONFIDENCE_CAP.get(len(evidence), 1.0))
    if all((d or 2) == 1 for _, d, _ in evidence):
        value = min(value, EASY_ONLY_CAP)
    return round(value * 100, 1)


def dimensions(evidence_by_dim: dict[str, list], recall_by_dim: dict[str, float] | None = None) -> dict[str, dict]:
    """Per dimension: evidence score, recall probability, shown score, number of answers, and `level`:
    the same without the thin-evidence caps. `shown` (capped) decides mastery; `level` decides what is weak,
    so one perfect first answer reads as "not proven yet", never as "not understood"."""
    out = {}
    for d in DIMS:
        ev = evidence_by_dim.get(d, [])
        score = evidence_score(ev)
        r = (recall_by_dim or {}).get(d)
        decay = r if r is not None and ev else 1.0
        out[d] = {"score": score, "recall": r, "shown": round(score * decay, 1), "n": len(ev),
                  "level": round(evidence_score(ev, capped=False) * decay, 1)}
    return out


def concept_status(evidence_by_dim: dict[str, list], recall_by_dim: dict[str, float] | None = None) -> dict:
    """Overall state from the five dimensions.

    mastery = mean shown score of all five (a dimension without evidence counts 0), as 0..1.
    status:  not_started (no evidence) / mastered (all five >= 80) / needs_relearning (understanding or the
    practised mean below 50) / cannot_apply_yet (practised mean >= 80 but application below 70) / shaky.
    """
    dims = dimensions(evidence_by_dim, recall_by_dim)
    practised = [v["level"] for v in dims.values() if v["n"]]
    overall = sum(v["shown"] for v in dims.values()) / len(DIMS)
    can_apply = dims["apply"]["n"] > 0 and dims["apply"]["level"] >= 70
    if not practised:
        status = "not_started"
    elif all(v["shown"] >= MASTERED for v in dims.values()):
        status = "mastered"
    elif (dims["understand"]["n"] and dims["understand"]["level"] < 50) or sum(practised) / len(practised) < 50:
        status = "needs_relearning"
    elif sum(practised) / len(practised) >= MASTERED and not can_apply:
        status = "cannot_apply_yet"
    else:
        status = "shaky"
    return {"mastery": round(overall / 100, 3), "can_apply": can_apply, "status": status, "dims": dims}


def next_step(dims: dict[str, dict]) -> dict:
    """The review rule: practise the first weak link in the chain understand > recall > explain > reason >
    apply (level below 60, so a dimension never practised counts as weak); then firming up the lowest
    dimension whose shown score is under 80 (thin or fading evidence); when all five are solid, a spot check
    on the dimension most likely forgotten."""
    reasons = {
        "understand": ("relearn", "还没真正理解：先重学，再答一道理解题"),
        "recall": ("recall", "理解了但记不住：不看提示主动回忆"),
        "explain": ("explain", "能回忆但讲不清：用自己的话解释"),
        "reason": ("reason", "会解释但推不出：条件变了会怎样"),
        "apply": ("apply", "会推导但不会用：分析一个新案例"),
    }
    for i, d in enumerate(DIMS):
        if dims[d]["level"] < WEAK:
            action, why = reasons[d]
            if i and not dims[d].get("n", 1):   # never asked: not a weakness, just the next thing to find out
                why = f"{DIM_LABEL[DIMS[i - 1]]}过关了，接着第一次测{DIM_LABEL[d]}"
            return {"dim": d, "action": action, "why": why}
    below = [k for k in DIMS if dims[k]["shown"] < MASTERED]
    if below:  # no weak link, but not solid yet: firm up the lowest
        d = min(below, key=lambda k: dims[k]["shown"])
        return {"dim": d, "action": "firm", "why": f"基本掌握但还不牢：巩固{DIM_LABEL[d]}"}
    d = min(DIMS, key=lambda k: (dims[k]["recall"] if dims[k]["recall"] is not None else 1.0, dims[k]["shown"]))
    return {"dim": d, "action": "check", "why": f"已经稳定掌握：抽查{DIM_LABEL[d]}"}
