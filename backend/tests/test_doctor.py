import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from shared import doctor, doctor_registry, service, readiness
from shared.models import Fingerprint, Score, Session
from shared.store import FileStore

FP = Fingerprint(os="Windows", python="Python 3.12.1", node="v20.12.0")


def scan(files, registry=None):
    return doctor.analyze(doctor.graph(files), FP, registry)


def test_static_python_conflict_and_markers():
    report = scan({
        "requirements.txt": 'Demo_Lib==1.2; sys_platform == "win32"\nfoo==2; python_version < "3.10"',
        "pyproject.toml": '[project]\ndependencies = ["demo-lib>=2", "foo==1"]',
        "backend/requirements.txt": "foo==3",
    })
    assert report["checked"] == 3
    assert len(report["issues"]) == 1
    issue = report["issues"][0]
    assert issue["package"] == "demo-lib"
    assert "requirements.txt" in str(issue["evidence"])
    assert "pyproject.toml" in str(issue["evidence"])


def test_static_unsupported_private_and_bad_files():
    report = scan({"requirements.txt":"secret @ https://private.example/token\n-r more.txt",
                   "package.json":'{"dependencies":{"bar":"workspace:*"}}',
                   "package-lock.json":"{"})
    assert report["notes"] and not report["issues"]
    assert "private.example" not in str(report)


@pytest.mark.parametrize("ranges,conflict", [
    (["^17", "^18"], True), (["^17 || ^18", "~18.2"], False),
    (["^0.2.0", "^0.3.0"], True), ([">1.0.0", "<1.0.1"], True),
    (["*", "1.x"], False), (["^4.9", ">=5"], True),
])
def test_npm_ranges(ranges, conflict):
    assert doctor.disjoint("npm", ranges) is conflict


def npm(react="^19", locked="19.0.0", peer="^18"):
    return {
        "web/package.json":json.dumps({"dependencies":{"react":react},
            "devDependencies":{"@test/plugin":"1.0.0"}}),
        "web/package-lock.json":json.dumps({"packages":{
            "node_modules/react":{"version":locked},
            "node_modules/@test/plugin":{"version":"1.0.0", "peerDependencies":{"react":peer}},
            "node_modules/@test/plugin/node_modules/react":{"version":"1.0.0"},
        }}),
    }


def test_peer_conflict_lock_and_nested_versions():
    report = scan(npm())
    assert report["issues"][0]["severity"] == "conflict"
    assert report["links"][0]["parent"] == "@test/plugin 1.0.0"
    assert not scan(npm(peer=">=18"))["issues"]
    assert scan(npm(locked="18.0.0",peer=">=18"))["issues"][0]["title"] == "Lockfile mismatch"
    assert "peer" in scan(npm(react=">=18"))["issues"][0]["title"]


def test_typescript_dev_dependency():
    report = scan({"package.json":json.dumps({"devDependencies":{"typescript":"^5.0"},
                                              "peerDependencies":{"typescript":"<5"}})})
    assert report["issues"][0]["package"] == "typescript"


def test_python_registry_graph_and_fix(monkeypatch):
    catalog = {
        ("a",""):{"1.0":None}, ("a","1.0"):{"version":"1.0","requires":["b<2"]},
        ("b",""):{"1.1":None, "2.0":None}, ("b","1.1"):{"version":"1.1"},
    }
    monkeypatch.setattr(doctor_registry, "fetch", lambda eco,n,v,t: catalog[(n,v)])
    report = scan({"requirements.txt":"a==1.0\nb==2.0"}, doctor_registry.Registry())
    assert "b==1.1" in report["issues"][0]["fix"]
    assert report["issues"][0]["severity"] == "conflict"
    report = scan({"requirements.txt":"a>=1.0\nb==2.0"}, doctor_registry.Registry())
    assert report["issues"][0]["severity"] == "review"


def test_registry_failure_is_partial(monkeypatch):
    def fail(*args):
        raise TimeoutError
    monkeypatch.setattr(doctor_registry,"fetch",fail)
    result = scan({"requirements.txt":"a==1"}, doctor_registry.Registry())
    assert result["notes"] and not result["issues"]


def test_score_recheck():
    session = Session("sid","url","complete",score=Score(), doctor_plan=doctor.graph(npm()), fingerprint=FP)
    doctor.apply_report(session, scan(npm()))
    readiness.calculate(session)
    conflict = session.score.percent
    assert session.score.status == "Blocked"
    assert next(p for p in session.score.breakdown if p["label"] == "Conflicts")["points"] == 7
    doctor.apply_report(session, scan(npm(peer="*")))
    readiness.calculate(session)
    assert session.score.percent > conflict and not session.score.blockers


def test_service_persistence_and_api(tmp_path,monkeypatch):
    import importlib.util
    spec = importlib.util.spec_from_file_location("doctor_test_api", Path(__file__).resolve().parents[1] / "dev_server.py")
    dev_server = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, dev_server)
    spec.loader.exec_module(dev_server)
    from shared import store as stores
    store = FileStore(str(tmp_path/"data.json"))
    monkeypatch.setattr(stores, "get_store", lambda: store)
    monkeypatch.setattr(service.agents, "refine_requirements",lambda req,*a,**kw:req)
    monkeypatch.setattr(service.agents, "score_machine",lambda *a:Score(percent=92))
    files = npm()
    session = service.create_local_session("test", files=files, store=store)
    result = service.ingest_results(session.session_id,{"fingerprint":{"os":"Windows","node":"20.0.0"}},store)
    assert result.doctor["issues"]
    assert result.score.status == "Blocked" and result.score.engine == "measured"
    assert "doctor_plan" not in result.to_public_dict()
    monkeypatch.setattr(doctor_registry, "fetch", lambda *args: {"18.1.0":{"version":"18.1.0"}})
    public = dev_server.check_registries(session.session_id)
    assert "18.1.0" in public["doctor"]["issues"][0]["fix"]
    assert store.get(session.session_id).doctor["online"]
    frames = public["crash_preview"]["frames"]
    assert len([f for f in frames if f["category"] == "dependency-conflict"]) == 1
    assert frames[public["crash_preview"]["predicted_fail_at"]-1]["status"] == "fail"
    assert len([b for b in public["score"]["blockers"] if b["id"]=="dependency-conflict"]) == 1
