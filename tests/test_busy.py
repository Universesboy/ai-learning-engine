"""The cloud host only lets the container sleep when /api/busy says no background work is running."""
import importlib

from fastapi.testclient import TestClient


def test_busy_follows_jobs(tmp_path, monkeypatch):
    monkeypatch.setenv("ENGINE_DATA", str(tmp_path))
    import lengine.api as api
    importlib.reload(api)
    c = TestClient(api.app)
    assert c.get("/api/busy").json() == {"busy": False}

    book = api.con.execute("INSERT INTO books(title, source_path, status) VALUES ('t', 'x.pdf', 'processing')").lastrowid
    job = api.con.execute("INSERT INTO jobs(book_id, status, stage) VALUES (?, 'running', 'chunk')", (book,)).lastrowid
    api.con.commit()
    assert c.get("/api/busy").json() == {"busy": True}

    # waiting for the learner to confirm the cost is not work in progress: the container may sleep
    api.con.execute("UPDATE jobs SET status='waiting' WHERE id=?", (job,))
    api.con.commit()
    assert c.get("/api/busy").json() == {"busy": False}

    from lengine import maintenance
    monkeypatch.setitem(maintenance._state, "running", True)
    assert c.get("/api/busy").json() == {"busy": True}
