"""Scripted stand-in for a model, used ONLY to test plumbing. Not a quality result."""
import json
import re
import zlib

import numpy as np

SIM = """<!doctype html><html><body><h1>需求与供给</h1><label>需求移动 <input type="range" id="d" min="-50" max="50" value="0"></label>
<svg width="300" height="200"><line id="dl" x1="20" y1="20" x2="280" y2="180" stroke="blue"/></svg><p id="eq"></p>
<div>简化说明：直线需求曲线。</div><div>来源：p.30</div>
<script>document.getElementById('d').addEventListener('input',e=>{document.getElementById('eq').textContent='移动 '+e.target.value})</script></body></html>"""

class FakeLLM:
    def __init__(self):
        self.calls = []
    def complete(self, system, user, purpose="chat", json_mode=False):
        self.calls.append(purpose)
        if purpose == "knowledge":
            return json.dumps({"concepts": [
                {"key": "demand", "name": "需求", "summary": "价格与需求量的关系", "kind": "concept", "form": "parametric", "requires": [], "pages": [24, 25]},
                {"key": "supply", "name": "供给", "summary": "价格与供给量的关系", "kind": "concept", "form": "parametric", "requires": [], "pages": [26]},
                {"key": "equilibrium", "name": "均衡", "summary": "需求量等于供给量", "kind": "design", "form": "parametric", "requires": ["demand", "supply"], "pages": [28]},
                {"key": "uncited", "name": "无引用", "summary": "x", "kind": "concept", "form": "definition", "pages": [999]}]})
        if purpose == "teach":
            if "Learner:" in user:
                if "不知道" in user.split("Learner:")[-1]:
                    return json.dumps({"reply": "还不对，提示：看替代效应 (p.24)", "understood": False,
                                       "error": {"what": "没说出原因", "why": "把相关当成因果"}, "related_weak": ["供给"],
                                       "next_question": f"价格下降时会怎样？（{len(self.calls)}）", "pages": [24]})
                return json.dumps({"reply": "对，(p.24)", "understood": True, "error": None, "related_weak": [],
                                   "next_question": f"若收入上升？（{len(self.calls)}）", "pages": [24]})
            return json.dumps({"explanation": "需求定律 (p.24)", "style": "analogy", "check_question": "为什么向下倾斜？", "expected_points": ["替代"], "pages": [24]})
        if purpose == "practice":
            dims = re.search(r"Dimensions: ([^\n]+)", user).group(1).split(", ")
            bank = {
                "understand": {"qtype": "single_choice", "difficulty": 2, "prompt": "需求定律说？", "choices": ["A 价格升需求量降", "B 价格升需求量升"], "answer": "A", "pages": [24]},
                "recall": {"qtype": "fill_in", "difficulty": 1, "prompt": "价格上升时，____下降", "answer": "需求量", "pages": [25]},
                "explain": {"qtype": "short_answer", "difficulty": 2, "prompt": "给没学过的人讲讲均衡", "answer": "两边力量相等", "rubric": "用自己的话", "pages": [28]},
                "reason": {"qtype": "short_answer", "difficulty": 3, "prompt": "如果供给突然减少，均衡会怎样？", "answer": "价格升", "rubric": "沿曲线", "pages": [28]},
                "apply": {"qtype": "application", "difficulty": 3, "prompt": "汽油价格上涨后…", "answer": "需求量下降", "rubric": "沿曲线移动", "pages": [28]},
            }
            asked = user.split("Already asked:", 1)[-1].split("Excerpts:", 1)[0]
            for d, q in bank.items():   # like a model that reads the list: something else when it was already asked
                if q["prompt"] in asked:
                    q["prompt"] = f"{zlib.crc32(asked.encode() + d.encode()):x} 换一个完全不同的情境来考同一个想法"
            return json.dumps({"questions": [{"dim": d, **bank[d]} for d in dims if d in bank]})
        if purpose == "grading":
            score = 0.9 if "很好的回答" in user else 0.5
            return json.dumps({"score": score, "error_type": "none" if score > 0.7 else "cannot_transfer",
                               "feedback": "提示：是沿曲线移动还是曲线移动？", "pages": [25]})
        if purpose == "visual":
            return json.dumps({"title": "供需", "html": SIM, "claims": ["需求向下倾斜 (p.24)"]})
        if purpose == "chapter":
            pages = [int(x) for x in re.findall(r"\[p\.(\d+)\]", user)[:2]] or [1]
            return json.dumps({"summary": "本章讲需求与供给。", "core_ideas": [{"text": "价格影响需求量", "pages": pages}],
                               "arguments": [{"claim": "需求定律", "evidence": "实例", "pages": [9999]}],
                               "cases": [{"name": "汽油价格", "point": "价格上升需求量下降", "pages": pages}]})
        if purpose == "relations":
            out = []
            for n, a, b in re.findall(r"### Pair (\d+)\n.*?passage A \[p\.\d+\]: (.*?)\n\nB: .*?passage B \[p\.\d+\]: (.*?)(?=\n\n### Pair|\Z)", user, re.S):
                n = int(n)
                bad = n == 2  # one invented quote per batch: must be discarded by the program
                out.append({"id": n, "relation": "extends" if n % 2 else "similar_to", "direction": "B->A", "confidence": 0.9,
                            "rationale": "A 说…；B 说…", "quote_a": a.strip()[:14], "quote_b": "原文里没有这句话的引用" if bad else b.strip()[:14]})
            return json.dumps({"pairs": out})
        if purpose == "crossbook":
            ps = dict(re.findall(r"\[(S\d+)\] [^\n]*\n([^\n]+)", user))
            first = next(iter(ps))
            return json.dumps({"by_book": [{"book": "Econ", "views": [{"text": "作者认为需求向下倾斜", "cites": [first], "quote": ps[first].strip()[:20]}]}],
                               "synthesis": [{"text": "两本书一致", "cites": [first], "quote": "这句不在原文里面"}], "gaps": ""})
        if purpose == "assistant":
            # one checked fact, one fact with a made-up quote, a cited note of the learner's, a question
            ps = dict(re.findall(r"\[([SBMG]\d+)\] [^\n]*\n([^\n]+)", user))
            if "提议能力等级" in system:   # a level proposal over the learner's records: asks for more than notes can carry
                ms = [k for k in ps if k.startswith("M")]
                return json.dumps({"summary": "记录显示能讲清", "points": [{"text": "你的记录讲清了这个概念", "type": "inference", "cites": ms[:1]}],
                                   "gaps": "", "proposal": self.proposal if hasattr(self, "proposal") else
                                   {"level": 6, "evidence_type": "project", "cites": ms[:1] + ["M99"], "reason": "记录里能用自己的话讲清（M1）"}})
            s1 = next(k for k in ps if k.startswith("S"))
            pts = [{"text": "原文说的是能力圈", "type": "fact", "cites": [s1], "quote": ps[s1].strip()[:10]},
                   {"text": "编出来的事实", "type": "fact", "cites": [s1], "quote": "原文里根本没有这一句话"},
                   {"text": "你可以先问自己", "type": "question", "cites": []}]
            m = next((k for k in ps if k.startswith("M")), None)
            if m:
                pts.append({"text": "你写过相关的想法", "type": "author", "cites": [m], "quote": ps[m].strip()[:10]})
            out = {"summary": "一句话总结", "points": pts, "gaps": ""}
            if "读完总结" in system:   # next steps: one resting on a record, one resting on nothing
                out["actions"] = [{"text": "下周把能力圈写下来", "when": "下周", "cites": [m or s1]},
                                  {"text": "没有依据的建议", "when": "", "cites": ["X9"]}]
            return json.dumps(out)
        if purpose == "topics":   # 美股 → a new topic, 格式 → only a source name (dropped), 跳过 → nothing, 多 → 4 names
            items = []
            for i, title in re.findall(r"- id=(\d+) \[[^\]]*\] ([^\n]+)", user):
                if "跳过" in title:
                    continue
                names = (["美股投资"] if "美股" in title else ["核心会员会议", "马斯克访谈"] if "格式" in title
                         else ["人物背景", "AI产业", "美股投资", "第四个"] if "多" in title else ["人物背景"])
                items.append({"id": int(i), "topics": names, "reason": f"标题讲{names[0]}"})
            return json.dumps({"items": items})
        if purpose == "category":
            if "id=" in user:   # episodes, a batch: 美股 titles get a new name, the rest an existing one, one is skipped
                items = []
                for i, title in re.findall(r"- id=(\d+) \[[^\]]*\] ([^\n]+)", user):
                    if "跳过" in title:
                        continue
                    cat = "美股投资" if "美股" in title else "会员播客" if "格式" in title else "人物背景"
                    items.append({"id": int(i), "category": cat, "new": cat == "美股投资", "reason": f"标题讲{cat}"})
                return json.dumps({"items": items})
            return json.dumps({"category": "经济", "reason": "讲需求与供给的经济学教材"})
        raise AssertionError(purpose)


class FakeEmbedder:
    """Deterministic bag-of-bigrams vectors: equal names give equal vectors, so candidates are predictable."""
    def _vec(self, text):
        v = np.zeros(1024, dtype=np.float32)
        t = re.sub(r"\s+", "", text.split("：")[0])
        for i in range(max(1, len(t) - 1)):
            v[zlib.crc32(t[i:i + 2].encode()) % 1024] += 1
        return v / (np.linalg.norm(v) or 1)

    def passages(self, texts):
        return np.array([self._vec(t) for t in texts], dtype=np.float32)

    def query(self, text):
        return self._vec(text.split("Query:")[-1])
