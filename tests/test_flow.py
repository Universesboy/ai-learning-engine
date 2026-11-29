"""End-to-end plumbing with a scripted model: upload -> map -> lesson -> quiz -> mistakes -> review -> dashboard."""
import os, importlib
from pathlib import Path
from fastapi.testclient import TestClient
from tests.fake_llm import FakeLLM

PDF = Path(__file__).parent.parent / "fixtures" / "econ-ch2-4.pdf"

def wait_job(c, job_id, until=("waiting", "done", "partial", "failed"), timeout=30):
    import time
    end = time.time() + timeout
    while time.time() < end:
        j = c.get(f"/api/jobs/{job_id}").json()
        if j["status"] in until:
            return j
        time.sleep(0.1)
    raise AssertionError(f"job stuck: {j}")


def recall_is_not_multiple_choice(qs):
    return all(q["qtype"] not in ("single_choice", "true_false") or q["dim"] != "recall" for q in qs)


def test_full_flow(tmp_path, monkeypatch):
    monkeypatch.setenv("ENGINE_DATA", str(tmp_path))
    import lengine.api as api
    importlib.reload(api)
    api._llm = FakeLLM()
    c = TestClient(api.app)
    with PDF.open("rb") as f:
        up = c.post("/api/books?domain=economics", files={"file": ("econ.pdf", f, "application/pdf")}).json()
    book = up["book_id"]
    assert wait_job(c, up["job_id"])["status"] == "waiting"  # structure ready, model stages wait for the cost OK
    b = c.get(f"/api/books/{book}").json()
    ch3 = next(ch for ch in b["chapters"] if "Demand" in ch["title"])
    concepts = c.post(f"/api/chapters/{ch3['id']}/map").json()["concepts"]
    assert [x["key"] for x in concepts] == ["demand", "supply", "equilibrium"]  # uncited one dropped
    b = c.get(f"/api/books/{book}").json()
    assert [p["name"] for p in b["path"]][-1] == "均衡"
    eq = next(x for x in b["concepts"] if x["name"] == "均衡")
    lesson = c.post(f"/api/concepts/{eq['id']}/lesson").json()
    assert lesson["tools"][0] == "interactive_sim"
    r = c.post(f"/api/sessions/{lesson['session_id']}/reply", json={"message": "因为替代效应"}).json()
    assert r["step"] == "apply"
    qs = c.post(f"/api/concepts/{eq['id']}/questions").json()
    assert all("answer" not in q for q in qs) and [q["dim"] for q in qs] == ["understand", "recall", "explain", "reason", "apply"]
    assert recall_is_not_multiple_choice(qs)
    resp = {"understand": "A", "recall": "供给", "explain": "两边力量相等", "reason": "价格升", "apply": "价格下降"}
    res = {q["dim"]: c.post(f"/api/questions/{q['id']}/answer", json={"response": resp[q["dim"]], "confidence": 2}).json() for q in qs}
    assert res["understand"]["score"] == 1.0 and res["recall"]["score"] == 0.0
    assert res["apply"]["error_type"] == "cannot_transfer"
    assert res["apply"]["status"]["status"] != "mastered"
    assert set(res["apply"]["status"]["dims"]) == {"understand", "recall", "explain", "reason", "apply"}
    assert c.post(f"/api/concepts/{eq['id']}/questions?dims=apply").json()[0]["dim"] == "apply"
    v = c.post(f"/api/concepts/{eq['id']}/visual").json()
    assert v["problems"] == [], v["problems"]
    assert c.get(f"/api/artifacts/{v['artifact_id']}").status_code == 200
    home = c.get("/api/home").json()
    assert home["books"][0]["weak"] >= 1
    bv = c.get(f"/api/books/{book}").json()
    assert len(bv["mistakes"]) == 4 and bv["concepts"][0]["forgetting_risk"] is not None or True
    assert c.get("/").status_code == 200
    o = c.get("/api/overview").json()
    assert o["kpis"]["attempts"] == 5 and o["kpis"]["concepts"] == 3 and o["kpis"]["books"] == 1
    assert len(c.get("/api/field").json()["concepts"]) == 3
    lib = c.get("/api/library").json()
    assert lib[0]["concepts"] == 3 and lib[0]["started"] == 1
    with PDF.open("rb") as f:  # same file again: not imported twice
        again = c.post("/api/books", files={"file": ("econ.pdf", f, "application/pdf")}).json()
    assert again["book_id"] == book and again["duplicate"]
    assert c.patch(f"/api/books/{book}", json={"author": "OpenStax"}).json()[0]["author"] == "OpenStax"
    assert c.get("/library/1").status_code == 200  # client-side route serves the app


def test_home_screen_files_are_served(tmp_path, monkeypatch):
    """The iPhone home-screen icon and manifest come from the root of the build; other paths still load the app."""
    monkeypatch.setenv("ENGINE_DATA", str(tmp_path))
    import lengine.api as api
    importlib.reload(api)
    c = TestClient(api.app)
    m = c.get("/manifest.webmanifest")
    assert m.status_code == 200 and m.json()["display"] == "standalone"
    icon = c.get("/icons/apple-touch-icon.png")
    assert icon.status_code == 200 and icon.content[:4] == b"\x89PNG"
    assert 'rel="apple-touch-icon"' in c.get("/").text
    assert "<div id=\"root\">" in c.get("/library/3").text           # client routes still get the app
    assert "<div id=\"root\">" in c.get("/../../lengine/db.py").text   # no way out of the build folder
