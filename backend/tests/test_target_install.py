import json
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "agent"))
import setup_check as agent


def github(path):
    return dict(session_id="a"*32, source="github", target_path=str(path),
                repo_url="https://github.com/example/demo", requirements={"runtime":"python"})


def fake_clone(url, path):
    root = Path(path)
    (root / ".git").mkdir()
    (root / "requirements.txt").write_text("")
    return "", True


def test_occupied_destination_preserved(tmp_path, monkeypatch):
    monkeypatch.setattr(agent, "git_clone", fake_clone)
    monkeypatch.setattr(agent, "run_install", lambda *a, **kw: dict(ok=True, logs=""))
    existing = tmp_path / ".venv"
    existing.mkdir()
    (existing / "original").write_text("keep")
    session = github(tmp_path)
    result = agent.install_target(session, 10)
    assert result["ok"] and result["destination"] == str(tmp_path/"demo")
    assert (existing / "original").read_text() == "keep"
    assert not agent.install_target(github(tmp_path), 10)["ok"]
    session["install"] = result
    assert agent.install_target(session, 10)["ok"]
    session["session_id"] = "b"*32
    assert not agent.install_target(session, 10)["ok"]


def test_reject_path_change_and_nonempty_clone(tmp_path):
    session = github(tmp_path)
    dest, _ = agent.target_destination(session)
    (dest/"data").write_text("important")
    assert not agent.install_target(session, 10, str(dest))["ok"]
    assert not agent.git_clone(session["repo_url"], str(dest))[1]
    assert (dest/"data").read_text() == "important"
    for bad in ["relative", str(tmp_path.anchor), str(tmp_path/".."/"other")]:
        assert not agent.install_target(github(bad), 1)["ok"]


def test_failure_keeps_checkout_and_retry_uses_it(tmp_path, monkeypatch):
    monkeypatch.setattr(agent, "git_clone", fake_clone)
    monkeypatch.setattr(agent, "run_install", lambda *a, **kw: dict(ok=False, logs="failed"))
    session = github(tmp_path/"new project")
    result = agent.install_target(session, 5)
    dest = Path(result["destination"])
    assert not result["ok"] and (dest/"requirements.txt").exists()
    session["install"] = result
    monkeypatch.setattr(agent, "git_clone", lambda *a: pytest.fail("unexpected clone"))
    monkeypatch.setattr(agent, "run_install", lambda *a, **kw: dict(ok=True, logs="ok"))
    assert agent.install_target(session, 5)["ok"]


def test_scan_does_not_install_and_boot_reuses_checkout(tmp_path, monkeypatch):
    session = github(tmp_path/"new")
    monkeypatch.setattr(agent,"api_get",lambda url: session)
    monkeypatch.setattr(agent,"fingerprint_machine",lambda req: dict(os="Windows",git="git"))
    monkeypatch.setattr(agent,"_print_fingerprint",lambda fp: None)
    monkeypatch.setattr(agent,"api_post",lambda url,body: session.update(body) or {})
    monkeypatch.setattr(agent,"git_clone",fake_clone)
    monkeypatch.setattr(agent,"run_install",lambda *args,**kwargs: dict(ok=True,attempted=True,logs=""))
    args = dict(session_id=session["session_id"], api="http://localhost")
    agent.run_session_check(**args)
    assert not Path(session["target_path"]).exists()
    assert session["environments"]["destination"] == session["target_path"]
    with pytest.raises(ValueError):
        agent.run_session_check(**args, skip_install=True, target_approval={"target_path":"elsewhere"})
    with pytest.raises(ValueError):
        agent.run_session_check(**args, skip_install=False, via_http=True)
    agent.run_session_check(**args, skip_install=False, via_http=True,
                            target_approval={**session,"attempt_id":"attempt","destination":session["target_path"]})
    assert session["install"]["attempt_id"] == "attempt"
    monkeypatch.setattr(agent,"git_clone",lambda *a: pytest.fail("recloned for boot"))
    boots = []
    monkeypatch.setattr(agent,"run_boot",lambda path,*args,**kw: boots.append((path,kw["persistent"])) or {"ok":True})
    agent.run_session_check(**args, skip_boot=False)
    assert boots == [(Path(session["target_path"]), True)]


@pytest.mark.skipif(not shutil.which("git") or not shutil.which("npm"), reason="requires Git and npm")
def test_real_offline_full_stack_install(tmp_path, monkeypatch):
    # This fixture uses only locally generated packages. No network or user projects.
    source = tmp_path/"source"
    backend = source/"backend"
    frontend = source/"frontend"
    backend.mkdir(parents=True)
    (frontend/"demo").mkdir(parents=True)
    wheel = "scout_fixture-1.0-py3-none-any.whl"
    with zipfile.ZipFile(backend/wheel, "w") as archive:
        dist = "scout_fixture-1.0.dist-info/"
        archive.writestr("scout_fixture.py","VALUE = 42")
        archive.writestr(dist+"METADATA","Metadata-Version: 2.1\nName: scout-fixture\nVersion: 1.0\n")
        archive.writestr(dist+"WHEEL","Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n")
        archive.writestr(dist+"RECORD","")
    (backend/"requirements.txt").write_text("./"+wheel+"\n")
    (frontend/"demo/package.json").write_text('{"name":"scout-test","version":"1.0.0"}')
    (frontend/"package.json").write_text(json.dumps({"name":"test","dependencies":{"scout-test":"file:./demo"}}))
    for args in (["init"],["add","."],["-c","user.name=Test","-c","user.email=test@example.invalid","commit","-m","test"]):
        subprocess.run(["git",*args],cwd=source,check=True,capture_output=True)
    monkeypatch.setenv("PIP_NO_INDEX","1")
    monkeypatch.setenv("npm_config_offline","true")
    monkeypatch.setenv("npm_config_cache",str(tmp_path/"cache"))
    clone = agent.git_clone
    monkeypatch.setattr(agent, "git_clone", lambda url,dest: clone(str(source),dest))
    dest = tmp_path/"target with spaces"
    result = agent.install_target(github(dest), 90)
    assert result["ok"], result["logs"]
    assert (dest/"frontend/node_modules/scout-test/package.json").exists()
    py = agent._venv_bin(dest/"backend/.venv","python")
    subprocess.run([str(py),"-I","-c","import scout_fixture;assert scout_fixture.VALUE==42"],check=True)
    assert not (dest/".setup-check").exists()
