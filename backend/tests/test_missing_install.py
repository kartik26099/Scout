import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "agent"))
import setup_check as agent
from shared import doctor, environments
from shared.models import Fingerprint, Requirements, Session


def write(path, content=""):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf8")


@pytest.fixture
def scan(tmp_path, monkeypatch):
    monkeypatch.setattr(agent, "cmd_version", lambda cmd: "v20.0.0")
    for name in ("_managed_roots", "_global_python_sites", "_global_npm_roots"):
        monkeypatch.setattr(agent, name, lambda home: [])
    for venv in ("first", "second"):
        write(tmp_path/venv/"pyvenv.cfg", "version = 3.12.1")
        write(tmp_path/venv/"Lib/site-packages/existing-1.0.dist-info/METADATA")
        write(tmp_path/venv/"Lib/site-packages/conflict-1.0.dist-info/METADATA")
    write(tmp_path/"node_modules/react/package.json", '{"version":"18.0.0"}')
    session = Session("1"*32, "https://github.com/demo/app", "complete", target_path=str(tmp_path),
                      agent_code="paired", requirements=Requirements(runtime="python"),
                      fingerprint=Fingerprint(os="Windows", node="v20.0.0"),
                      doctor_plan=doctor.graph({
                          "requirements.txt": "existing==1.0\nabsent>=2\nconflict>=2",
                          "package.json": '{"dependencies":{"react":"^18","@types/node":"^20"}}'}))
    raw = agent.inventory_environments(str(tmp_path), session.environment_packages(),
                                       {"node":"v20.0.0"}, {})
    session.environments = environments.compare(session, raw)
    monkeypatch.setattr(agent, "api_get", lambda url: session.to_public_dict())

    def post(url, data):
        assert url.endswith("/inventory")
        report = environments.compare(session, data["inventory"])
        if data["save"]:
            session.environments = report
        return report
    monkeypatch.setattr(agent, "api_post", post)
    tickets = {}
    def action(location="second", **kwargs):
        handle = next(i["env_id"] for i in session.environments["items"] if i["location"] == location)
        body = dict(session_id=session.session_id, env_id=handle, root=".", action="review")
        return agent.environment_action({**body, **kwargs}, "https://example.test", "paired", tickets)
    return action


def test_only_absent_in_selected_venv(scan, tmp_path, monkeypatch):
    review = scan()
    assert review["specs"] == {"absent":"absent>=2"}
    assert Path(review["path"]) == tmp_path/"second/Lib/site-packages"

    def stage(folder, eco, version, specs):
        assert specs == review["specs"]
        write(folder/"absent-2.1.dist-info/METADATA")
        write(folder/"absent/__init__.py")
    monkeypatch.setattr(agent, "_stage_missing", stage)
    approval = dict(ticket=review["ticket"], approved=True, action="install")
    report = scan(**approval, path="untrusted", specs={"extra":"extra"})["report"]
    assert not (tmp_path/"first/Lib/site-packages/absent").exists()
    assert (tmp_path/"second/Lib/site-packages/absent").is_dir()
    result = next(i for i in report["items"] if i["location"] == "second")
    assert result["comparisons"][0]["matched"] == 2
    with pytest.raises(ValueError, match="expired"):
        scan(**approval)


def test_changed_or_unapproved_plan(scan, tmp_path):
    ticket = scan()["ticket"]
    with pytest.raises(ValueError, match="approval"):
        scan(action="install", ticket=ticket)
    with pytest.raises(ValueError, match="changed"):
        scan("first", action="install", ticket=ticket, approved=True)
    ticket = scan()["ticket"]
    write(tmp_path/"second/Lib/site-packages/absent-2.1.dist-info/METADATA")
    with pytest.raises(ValueError, match="changed"):
        scan(action="install", ticket=ticket, approved=True)


def test_scoped_npm_only_direct_packages(scan, tmp_path, monkeypatch):
    review = scan("node_modules")
    assert review["specs"] == {"@types/node":"@types/node@^20"}
    def stage(folder, *args):
        write(folder/"node_modules/@types/node/package.json", '{"version":"20.1.0"}')
        write(folder/"node_modules/@types/node/node_modules/extra/package.json")
        write(folder/"node_modules/transitive/package.json")
    monkeypatch.setattr(agent, "_stage_missing", stage)
    scan("node_modules", action="install", ticket=review["ticket"], approved=True)
    assert (tmp_path/"node_modules/@types/node/package.json").exists()
    assert not (tmp_path/"node_modules/transitive").exists()
    assert not (tmp_path/"node_modules/@types/node/node_modules").exists()
    assert scan("node_modules")["specs"] == {}


def test_collision_keeps_existing_files(scan, tmp_path, monkeypatch):
    site = tmp_path/"second/Lib/site-packages"
    write(site/"absent/file", "original")
    def stage(folder, *args):
        write(folder/"absent-2.1.dist-info/METADATA")
        write(folder/"absent/file", "replacement")
    monkeypatch.setattr(agent, "_stage_missing", stage)
    with pytest.raises(ValueError, match="already exists"):
        scan(action="install", ticket=scan()["ticket"], approved=True)
    assert (site/"absent/file").read_text() == "original"
    assert not (site/"absent-2.1.dist-info").exists()


def test_unsafe_requirements_and_unknowns():
    row = dict(runtime="match", pin_status="unknown", checks=[
        dict(name="pkg", status="unknown", need="any")])
    assert agent.missing_specs("python", row) == {}
    row["checks"] = [dict(name="pkg", status="missing", need="file:///tmp/pkg")]
    with pytest.raises(ValueError):
        agent.missing_specs("python", row)
    row["runtime"] = "mismatch"
    with pytest.raises(ValueError, match="runtime"):
        agent.missing_specs("npm", row)


def test_inventory_refresh_preserves_session(tmp_path, monkeypatch):
    import dev_server
    from shared import store
    from fastapi import HTTPException

    db = store.FileStore(str(tmp_path/"db.json"))
    monkeypatch.setattr(store, "get_store", lambda: db)
    session = Session("a"*32, "https://github.com/demo/app", "complete", agent_code="abc",
                      requirements=Requirements(runtime="python"), target_path=str(tmp_path),
                      fingerprint=Fingerprint(os="Windows"),
                      environments={"items":[], "destination":"keep"},
                      doctor_plan=doctor.graph({"requirements.txt":"demo==1.0"}))
    session.install.logs = "prior install"
    db.put(session)
    raw = dict(items=[dict(ecosystem="python", kind="Python venv", version="3.12.1",
                           location=".venv", env_id="b"*32, packages={"demo":"1.0"}, complete=True)])
    with pytest.raises(HTTPException) as denied:
        dev_server.refresh_inventory(session.session_id, {"inventory":raw})
    assert denied.value.status_code == 409
    body = dict(inventory=raw, agent_code="abc")
    assert dev_server.refresh_inventory(session.session_id, body)["items"][0]["comparisons"][0]["matched"] == 1
    assert db.get(session.session_id).environments["items"] == []
    dev_server.refresh_inventory(session.session_id, {**body,"save":True})
    saved = db.get(session.session_id)
    assert saved.environments["destination"] == "keep"
    assert saved.environments["items"][0]["env_id"] == "b"*32
    assert saved.install.logs == "prior install"
