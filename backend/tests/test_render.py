"""Optional integration test. Use a fresh disposable PostgreSQL DB and built UI."""
import os
import sys
from pathlib import Path

import pytest


@pytest.mark.skipif(not os.getenv("SCOUT_TEST_DATABASE_URL"), reason="needs disposable Postgres")
def test_render_pairing(monkeypatch):
    import psycopg
    from fastapi.testclient import TestClient

    backend = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(backend))
    url = os.environ["SCOUT_TEST_DATABASE_URL"]
    with psycopg.connect(url) as db:
        db.execute("create role anon")
        db.execute("create role authenticated")
        db.execute((backend / "supabase.sql").read_text())
    origin = "https://scout-test.onrender.com"
    monkeypatch.setenv("SCOUT_DATABASE_URL", url)
    monkeypatch.setenv("RENDER_EXTERNAL_URL", origin)
    for key in ("GROQ_API_KEY", "GEMINI_API_KEY", "OPENAI_API_KEY", "OLLAMA_MODEL"):
        monkeypatch.setenv(key, "")
    import dev_server

    code = "ab" * 16
    with TestClient(dev_server.app, base_url=origin) as client:
        assert client.get("/").status_code == 200
        assert client.get("/health").json()["storage"] == "postgres"
        assert origin in client.get("/agent.py").text
        assert origin in client.get("/agent/connect.cmd").text
        fp = {"os": "Windows", "python": "3.12.10"}
        hb = {"code": code, "fingerprint": fp}
        assert not client.post("/agent/heartbeat", json=hb).json()["stop"]
        assert client.get("/agent/status?code=" + code).json()["fingerprint"] == fp
        result = client.post("/sessions/local-intent", json={"agent_code": code, "local_path": "test"})
        sid = result.json()["session_id"]
        assert client.get("/agent/pending?code=" + code).json()["sessions"][0]["session_id"] == sid
        path = "/sessions/" + sid
        files = {"requirements.txt": "requests==2.32.3"}
        assert client.post(path + "/hydrate", json={"files": files}).is_success
        assert client.post(path + "/results", json={"fingerprint": fp}).json()["status"] == "complete"
        assert client.get(path).json()["status"] == "complete"
        assert not client.get("/agent/pending?code=" + code).json()["sessions"]
        assert client.post("/agent/stop", json={"code": code}).is_success
        assert client.post("/agent/heartbeat", json=hb).json()["stop"]
        assert not client.post("/agent/heartbeat", json=hb).json()["stop"]
