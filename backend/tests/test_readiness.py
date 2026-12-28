import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT/"agent"))
sys.path.insert(0, str(ROOT/"backend"))
import setup_check
import dev_server
from shared import doctor, environments, readiness, store
from shared.models import BootResult, Fingerprint, InstallResult, Requirements, Score, Session


def item(key, packages, node=False):
    return dict(kind="Node modules" if node else "Python venv", ecosystem="npm" if node else "python",
                version="20.0.0" if node else "3.12.1", env_id=key*32, scope="folder",
                location=key, packages=packages, complete=True)


def fixture():
    files = {"backend/requirements.txt":"demo>=2\nextra>=1",
             "web/package.json":json.dumps({"dependencies":{"react":"^18"}})}
    session = Session("a"*32, "url", "complete", source="local",
        requirements=Requirements(runtime="python", package_manager="pip", env_vars=["KEY"],
                                  install_command="pip install", start_command="python app.py"),
        fingerprint=Fingerprint(os="Windows", arch="AMD64", python="3.8", node="20.0.0",
                                env_vars_present=["KEY"], pip="24", npm="10"),
        install=InstallResult(attempted=True, ok=True), boot=BootResult(attempted=True, ok=True),
        doctor_plan=doctor.graph(files), score=Score())
    session.doctor = doctor.analyze(session.doctor_plan, session.fingerprint)
    report = {"items":[item("b", {"demo":"1.0"}), item("c", {"demo":"2.0","extra":"1.0"}),
                       item("d", {"react":"18.2.0"}, True), item("e", {}, True)]}
    session.environments = environments.compare(session, report)
    readiness.calculate(session)
    return session, report


def parts(score):
    return {p["label"]:p for p in score.breakdown}


def test_per_environment_scores_and_selection(monkeypatch, tmp_path):
    s, _ = fixture()
    assert s.score.percent == 100 and s.score.status == "Verified"
    assert sum(p["weight"] for p in s.score.breakdown) == 100
    expected = s.environments["items"][0]["comparisons"][0]["readiness"]
    db = store.FileStore(str(tmp_path/"sessions.json"))
    monkeypatch.setattr(store, "get_store", lambda: db)
    db.put(s)
    result = dev_server.select_environment(s.session_id, {"root":"backend", "env_id":"b"*32})
    assert result["score"]["percent"] == expected < 100
    saved = db.get(s.session_id)
    assert readiness.selected(saved.environments) == {("python","backend"):"b"*32, ("npm","web"):"d"*32}
    assert parts(saved.score)["Availability"]["points"] == 13.33
    assert parts(saved.score)["Versions"]["points"] == 7.5
    assert saved.score.change["delta"] == expected-100
    with pytest.raises(dev_server.HTTPException):
        dev_server.select_environment(s.session_id, {"root":"web", "env_id":"b"*32})


def test_conflicts_dedup_and_repeat():
    s, _ = fixture()
    issue = dict(ecosystem="npm",root="web",package="react",title="Lockfile mismatch",severity="conflict",evidence=[])
    s.doctor["issues"] = [issue,issue,{**issue, "package":"other", "severity":"review"}]
    for _ in range(2):
        readiness.calculate(s)
        assert parts(s.score)["Conflicts"]["points"] == 7.5
        assert s.score.percent > 72 and s.score.status == "Blocked"


def test_selective_install_refresh(monkeypatch, tmp_path):
    s, report = fixture()
    s.install = InstallResult()
    readiness.calculate(s, {("npm","web"):"e"*32})
    old = s.score.percent
    db = store.FileStore(str(tmp_path/"sessions.json"))
    db.put(s)
    monkeypatch.setattr(store, "get_store", lambda: db)
    report["items"][3]["packages"]["react"] = "18.2.0"
    result = dev_server.refresh_inventory(s.session_id, dict(inventory=report,save=True,env_id="e"*32,root="web"))
    assert result["score"]["percent"] > old
    saved = db.get(s.session_id)
    assert parts(saved.score)["Installation"]["points"] == 2.5
    assert not saved.install.attempted and saved.score.status == "Unverified"


def test_explicit_hardware_and_unknown_checks(monkeypatch):
    s, _ = fixture()
    req = s.requirements
    req.hardware = readiness.requirements({"package.json":'{"os":["win32"],"cpu":["x64"]}',
        "scout.json":'{"ram_mb":8192,"disk_mb":4096,"cuda":"12.1","nvidia_gpu":true,"libraries":["z","../file"]}'})
    assert req.hardware["libraries"] == ["z"]
    s.fingerprint.ram_mb = 16384
    s.fingerprint.disk_mb = 2000
    s.fingerprint.hardware = {"cuda":"12.10", "libraries":{"z":True}}
    readiness.calculate(s)
    check = parts(s.score)["Configuration"]
    assert "Free disk" in check["detail"] and "Unchecked · NVIDIA GPU" in check["detail"]
    assert check["status"] == "Blocked"
    s.fingerprint.disk_mb = 5000
    readiness.calculate(s)
    assert s.score.status == "Unverified"
    s.fingerprint.hardware["nvidia_gpu"] = True
    readiness.calculate(s)
    assert s.score.percent == 100
    monkeypatch.setattr(setup_check,"port_open",lambda p: True)
    assert setup_check.hardware_facts({"health_port":8000}) == {"port_free":False}
    assert setup_check.hardware_facts({}) == {}


def test_selected_python_controls_markers():
    s, raw = fixture()
    s.doctor_plan = doctor.graph({"backend/requirements.txt":
        'demo>=2\ndemo==1; python_version < "3.11"'})
    raw["items"] = raw["items"][:2]
    raw["items"][0]["version"] = "3.10.1"
    raw["items"][0]["packages"] = {"demo":"2.0"}
    s.environments = environments.compare(s, raw)
    readiness.calculate(s, {("python","backend"):"c"*32}, refresh_doctor=True)
    assert not s.doctor["issues"]
    projected = s.environments["items"][0]["comparisons"][0]["readiness"]
    readiness.calculate(s, {("python","backend"):"b"*32})
    assert s.doctor["issues"][0]["package"] == "demo"
    assert s.score.percent == projected
    assert parts(s.score)["Conflicts"]["points"] == 6


def test_unverified_not_counted_as_success():
    s, _ = fixture()
    s.install = InstallResult()
    s.boot = BootResult()
    s.environments = None
    readiness.calculate(s)
    checks = parts(s.score)
    assert checks["Availability"]["status"] == "Unverified"
    assert checks["Versions"]["status"] == "N/A"
    assert checks["Startup"]["points"] == checks["Installation"]["points"] == 0
    assert s.score.percent < 100
