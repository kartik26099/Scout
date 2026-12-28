from __future__ import annotations

import os
import subprocess
import sys
import threading
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse
from pydantic import BaseModel

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from shared import readiness
from shared.models import to_dict  # noqa: E402
from shared.service import (  # noqa: E402
    agent_heartbeat,
    agent_status,
    create_local_intent,
    hydrate_local_session,
    request_agent_stop,
    create_local_session,
    create_session,
    get_session,
    ingest_results,
    list_pending_sessions,
    public_api_base,
)

AGENT_FILE = ROOT.parent / "agent" / "setup_check.py"
AGENT_PORT = int(os.environ.get("AGENT_PORT", "9877"))

RENDER_URL = os.environ.get("RENDER_EXTERNAL_URL", "").rstrip("/")
if RENDER_URL:
    os.environ["PUBLIC_API_BASE"] = RENDER_URL
    os.environ["AUTO_START_AGENT"] = "0"
    os.environ["BEDROCK_DISABLED"] = "1"

app = FastAPI(title="Setup Readiness Checker", version="0.1.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=[RENDER_URL] if RENDER_URL else ["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


class CreateSessionBody(BaseModel):
    target_path: str | None = None
    repoUrl: str | None = None
    repo_url: str | None = None
    agent_code: str | None = None
    agentCode: str | None = None


class CreateLocalSessionBody(BaseModel):
    local_path: str
    files: dict[str, str] | None = None
    tree_paths: list[str] | None = None
    agent_code: str | None = None
    agentCode: str | None = None


class HydrateBody(BaseModel):
    files: dict[str, str] | None = None
    tree_paths: list[str] | None = None


class AgentHeartbeatBody(BaseModel):
    fingerprint: dict | None = None
    code: str


class IngestBody(BaseModel):
    environments: dict | None = None
    probe: dict | None = None
    fingerprint: dict | None = None
    install: dict | None = None
    boot: dict | None = None


@app.get("/health")
def health() -> dict:
    from shared.bedrock import last_error, llm_status

    status = llm_status()
    if RENDER_URL:
        status.pop("last_error", None)
    return {
        "service": "setup-readiness",
        "storage": "postgres" if os.environ.get("SCOUT_DATABASE_URL") else (
            "dynamodb" if os.environ.get("SESSIONS_TABLE") else "file"
        ),
        "ok": True,
        "agent_port": AGENT_PORT,
        "bedrock": {
            "enabled": status.get("provider") == "bedrock" and status.get("enabled"),
            "model": status.get("model") if status.get("provider") == "bedrock" else None,
            "last_error": None if RENDER_URL else last_error(),
        },
        "llm": status,
    }


@app.get("/health/ready")
def readiness_probe() -> dict:
    """Verify the application can read its session table without exposing stored data."""
    try:
        get_session("startup-check")
    except Exception:
        raise HTTPException(503, "Session storage unavailable") from None
    return {"ok": True, "storage": "postgres" if os.environ.get("SCOUT_DATABASE_URL") else "other"}


@app.get("/agent.py")
def agent_script(request: Request) -> PlainTextResponse:
    if not AGENT_FILE.exists():
        raise HTTPException(status_code=404, detail="agent script not packaged")
    text = AGENT_FILE.read_text(encoding="utf-8")
    api = RENDER_URL or str(request.base_url).rstrip("/")
    text = text.replace("__DEFAULT_API__", api)
    text = text.replace("http://127.0.0.1:8787", api)
    return PlainTextResponse(text, media_type="text/x-python; charset=utf-8")


@app.get("/sessions")
def sessions_hint() -> dict:
    return {"ok": True, "hint": "POST /sessions with {\"repoUrl\": \"https://github.com/owner/repo\"}"}


@app.post("/sessions")
def post_session(body: CreateSessionBody) -> JSONResponse:
    repo_url = (body.repoUrl or body.repo_url or "").strip()
    if not repo_url:
        raise HTTPException(status_code=400, detail="repoUrl is required")
    code = (body.agent_code or body.agentCode or "").strip() or None
    session = create_session(repo_url, agent_code=code, target_path=body.target_path)
    status = 201 if session.status != "error" else 400
    # Local-only: kick sidecar on same machine. Amplify uses agent poll instead.
    if not RENDER_URL and session.status == "awaiting_agent" and not code:
        _try_trigger_agent(session.session_id)
    return JSONResponse(session.to_public_dict(), status_code=status)


@app.post("/sessions/local")
def post_local_session(body: CreateLocalSessionBody) -> JSONResponse:
    try:
        session = create_local_session(
            body.local_path,
            files=body.files,
            tree_paths=body.tree_paths,
            agent_code=(body.agent_code or body.agentCode or "").strip() or None,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    status = 201 if session.status != "error" else 400
    return JSONResponse(session.to_public_dict(), status_code=status)


@app.post("/sessions/local-intent", status_code=201)
def local_intent(body: CreateLocalSessionBody) -> dict:
    try:
        return to_dict(create_local_intent(body.local_path, body.agent_code or body.agentCode))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/sessions/{session_id}/hydrate")
def hydrate(session_id: str, body: HydrateBody) -> dict:
    try:
        return hydrate_local_session(session_id, body.files, body.tree_paths).to_public_dict()
    except KeyError as exc:
        raise HTTPException(404, "session not found") from exc


@app.post("/agent/stop")
def stop_agent(body: AgentHeartbeatBody) -> dict:
    try:
        return request_agent_stop(body.code)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc


@app.get("/agent/connect.cmd")
def connector() -> PlainTextResponse:
    from lambdas.agent_bridge.handler import _bootstrap_cmd

    # Only server configuration may enter a downloadable batch script.
    return PlainTextResponse(
        _bootstrap_cmd(public_api_base(), RENDER_URL or "http://127.0.0.1:5173"),
        media_type="application/octet-stream",
        headers={"Content-Disposition": 'attachment; filename="Scout-Connect.cmd"'},
    )


@app.get("/agent/pending")
def agent_pending(code: str = "") -> dict:
    return {"ok": True, "sessions": list_pending_sessions(code)}


@app.get("/agent/status")
def agent_status_route(code: str = "") -> dict:
    return agent_status(code)


@app.post("/agent/heartbeat")
def agent_heartbeat_route(body: AgentHeartbeatBody) -> dict:
    try:
        return agent_heartbeat(body.code, fingerprint=body.fingerprint)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/sessions/{session_id}/doctor")
def check_registries(session_id: str) -> dict:
    from shared import doctor
    from shared.doctor_registry import Registry
    from shared.store import get_store

    store = get_store()
    session = store.get(session_id)
    if not session:
        raise HTTPException(404, "Session not found")
    if session.status != "complete" or not session.doctor_plan or not session.fingerprint:
        raise HTTPException(409, "Complete a new scan before checking registries.")
    report = doctor.analyze(session.doctor_plan, session.fingerprint, Registry(),
                            versions=readiness.versions(session.environments))
    current = store.get(session_id)
    if not current or current.updated_at != session.updated_at or current.status != "complete":
        raise HTTPException(409, "Scan changed during lookup. Retry with the latest results.")
    doctor.apply_report(session, report)
    readiness.calculate(session)
    store.update(session)
    return session.to_public_dict()


@app.post("/sessions/{session_id}/doctor/resolve/{index}")
def resolve_conflict(session_id: str, index: int, finding: dict) -> dict:
    from shared import bedrock, doctor

    session = get_session(session_id)
    if not session:
        raise HTTPException(404, "Session not found")
    issues = (session.doctor or {}).get("issues", [])
    if (session.status != "complete" or not 0 <= index < len(issues)
            or issues[index] != finding):
        raise HTTPException(409, "This finding changed. Refresh the scan and ask again.")
    if not os.environ.get("GROQ_API_KEY", "").strip():
        raise HTTPException(503, "Set GROQ_API_KEY on the Scout backend to ask Groq.")
    issue = issues[index]
    runtime = doctor.runtime(session.fingerprint, issue["ecosystem"]) if session.fingerprint else None
    answer = bedrock.groq_conflict_advice(issue, runtime)
    if not answer:
        raise HTTPException(502, "Groq could not provide a complete answer. Retry later or use the suggested fix.")
    return {"answer": answer.strip()}


@app.get("/sessions/{session_id}")
def read_session(session_id: str) -> dict:
    session = get_session(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="session not found")
    return session.to_public_dict()


@app.post("/sessions/{session_id}/readiness")
def select_environment(session_id: str, body: dict) -> dict:
    from shared.store import get_store

    store = get_store()
    session = store.get(session_id)
    if not session or session.status != "complete" or not session.score or not session.environments:
        raise HTTPException(409, "Complete a fresh scan first.")
    choices = readiness.selected(session.environments)
    for item in session.environments["items"]:
        if not item.get("env_id") or item["env_id"] != body.get("env_id"):
            continue
        for row in item["comparisons"]:
            if row["root"] == body.get("root") and "readiness" in row:
                choices[item["ecosystem"], row["root"]] = item["env_id"]
                readiness.calculate(session, choices)
                store.update(session)
                return {**session.environments, "score": to_dict(session.score),
                        "doctor": session.doctor, "crash_preview":session.crash_preview}
    raise HTTPException(409, "Environment unavailable. Scan again.")


@app.post("/sessions/{session_id}/inventory")
def refresh_inventory(session_id: str, body: dict) -> dict:
    """Update only environment comparisons. Keep prior install, boot and diagnosis results."""
    from shared import environments
    from shared.store import get_store

    store = get_store()
    session = store.get(session_id)
    if not session:
        raise HTTPException(404, "Session not found")
    if (session.status != "complete" or not session.fingerprint or not session.environments
            or session.agent_code != body.get("agent_code") or not isinstance(body.get("inventory"), dict)):
        raise HTTPException(409, "Reconnect this agent and scan again.")
    report = environments.compare(session, body["inventory"])
    for field in ("destination", "destination_error"):
        if field in session.environments:
            report[field] = session.environments[field]
    if body.get("save") is True:
        choices = readiness.selected(session.environments)
        prior = {(i.get("env_id"), r["root"]):r for i in session.environments["items"]
                 for r in i["comparisons"] if i.get("env_id")}
        for item in report["items"]:
            for row in item["comparisons"]:
                key = item.get("env_id"), row["root"]
                old = prior.get(key, {})
                if old.get("verified_install") and row["checks"] == old["checks"]:
                    row["verified_install"] = True
                if old and key == (body.get("env_id"), body.get("root")):
                    choices[item["ecosystem"], row["root"]] = key[0]
                    missing = {c["name"] for c in old["checks"] if c["status"] == "missing"}
                    matched = {c["name"] for c in row["checks"] if c["status"] == "match"}
                    row["verified_install"] = bool(missing and missing <= matched)
        session.environments = report
        readiness.calculate(session, choices)
        store.update(session)
        return {**report, "score": to_dict(session.score) if session.score else None}
    return report


@app.post("/sessions/{session_id}/results")
def post_results(session_id: str, body: IngestBody) -> dict:
    try:
        session = ingest_results(
            session_id,
            {
                "fingerprint": body.fingerprint,
                "install": body.install,
                "boot": body.boot,
                "probe": body.probe,
                "environments": body.environments,
            },
        )
    except KeyError:
        raise HTTPException(status_code=404, detail="session not found")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return session.to_public_dict()


def _try_trigger_agent(session_id: str) -> None:
    """Best-effort: ask the local sidecar to run this session (same machine as this API)."""

    def _run() -> None:
        try:
            import json
            import urllib.request

            api = public_api_base()
            payload = json.dumps(
                {
                    "session_id": session_id,
                    "api": api,
                    "skip_install": True,
                    "skip_boot": True,
                }
            ).encode()
            req = urllib.request.Request(
                f"http://127.0.0.1:{AGENT_PORT}/run",
                data=payload,
                method="POST",
                headers={"Content-Type": "application/json"},
            )
            urllib.request.urlopen(req, timeout=2)
        except Exception:
            pass

    threading.Thread(target=_run, daemon=True).start()


def _ensure_agent_sidecar() -> None:
    if os.environ.get("AUTO_START_AGENT", "1") not in {"1", "true", "True", "yes"}:
        return
    if not AGENT_FILE.exists():
        return

    def _serve() -> None:
        try:
            subprocess.Popen(
                [sys.executable, str(AGENT_FILE), "serve", "--port", str(AGENT_PORT)],
                cwd=str(ROOT.parent),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except Exception:
            pass

    threading.Thread(target=_serve, daemon=True).start()


@app.on_event("startup")
def _on_startup() -> None:
    if RENDER_URL:
        from shared.store import get_store
        # Fail startup if credentials or the Supabase schema are missing.
        store = get_store()
        store.get("startup-check")
        store.get_agent_heartbeat("startup-check")
    else:
        _ensure_agent_sidecar()


if RENDER_URL:
    from fastapi.staticfiles import StaticFiles
    app.mount("/", StaticFiles(directory=ROOT.parent / "frontend" / "dist", html=True))


if __name__ == "__main__":
    import uvicorn

    host = os.environ.get("HOST", "127.0.0.1")
    port = int(os.environ.get("PORT", "8787"))
    os.environ.setdefault("PUBLIC_API_BASE", f"http://{host}:{port}")
    # Local demo: heuristics unless Groq/OpenAI/Gemini/Ollama or Bedrock is set.
    from shared.bedrock import groq_or_openai_configured

    if groq_or_openai_configured():
        os.environ["BEDROCK_DISABLED"] = "1"
    elif not os.environ.get("BEDROCK_MODEL_ID"):
        os.environ.setdefault("BEDROCK_DISABLED", "1")
    os.chdir(ROOT)
    _ensure_agent_sidecar()
    from shared.bedrock import llm_status

    st = llm_status()
    print(
        f"API http://{host}:{port}  agent :{AGENT_PORT}  "
        f"llm={st.get('provider') or 'off'} model={st.get('model') or '-'}"
    )
    uvicorn.run("dev_server:app", host=host, port=port, reload=False)
