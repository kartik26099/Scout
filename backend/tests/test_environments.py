import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "agent"))
import setup_check
from shared import doctor, environments, service
from shared.models import Fingerprint, Requirements, Score, Session
from shared.store import FileStore


def put(path, text=""):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf8")


def session_for(root, files):
    return Session("sid", "https://github.com/demo/app", "complete", target_path=str(root),
                   requirements=Requirements(runtime="python"),
                   doctor_plan=doctor.graph(files),
                   fingerprint=Fingerprint(os="Windows", python="Python 3.13.0"))


def scan(root, session):
    return setup_check.scan_environments(str(root), session.to_public_dict()["environment_packages"])


def test_compare_virtualenvs_and_conditional_dependencies(tmp_path):
    session = session_for(tmp_path, {
        "pyproject.toml": '[project]\nrequires-python=">=3.11,<3.13"\ndependencies=["demo>=2"]',
        "requirements.txt": 'backport; python_version < "3.11"',
    })
    for name, py, pkg in [("backend/.venv", "3.12.1", "2.1"), ("legacy", "3.10.0", "1.1")]:
        put(tmp_path/name/"pyvenv.cfg", "version = " + py)
        put(tmp_path/name/"Lib"/"site-packages"/f"demo-{pkg}.dist-info"/"METADATA")
        put(tmp_path/name/"Lib"/"site-packages"/"private-1.0.dist-info"/"METADATA")
    payload = scan(tmp_path, session)
    assert "private" not in json.dumps(payload)
    report = environments.compare(session, payload)
    rows = {i["location"]:i["comparisons"][0] for i in report["items"]}
    assert rows["backend/.venv"]["best"]
    assert rows["backend/.venv"]["matched"] == 1
    assert len(rows["backend/.venv"]["checks"]) == 1
    assert rows["legacy"]["runtime"] == "mismatch"
    assert {c["status"] for c in rows["legacy"]["checks"]} == {"mismatch","missing"}


def test_conda_and_posix_layout(tmp_path):
    session = session_for(tmp_path, {"requirements.txt":"my-pkg==1.0"})
    put(tmp_path/"conda-meta"/"python.json", '{"name":"python","version":"3.12.0"}')
    put(tmp_path/"conda-meta"/"my.json", '{"name":"my_pkg","version":"1.0"}')
    entry = scan(tmp_path, session)["items"][0]
    assert entry["kind"] == "Conda" and entry["version"] == "3.12.0"
    assert entry["packages"]["my-pkg"] == "1.0"
    venv = tmp_path / "unix"
    put(venv/"pyvenv.cfg", "version_info = 3.11.1.final.0")
    put(venv/"lib/python3.11/site-packages/my_pkg-1.0.dist-info/METADATA")
    assert scan(venv, session)["items"][0]["packages"] == {"my-pkg":"1.0"}


def test_npm_scoped_typescript_and_pin(tmp_path):
    session = session_for(tmp_path, {"web/package.json":json.dumps({
        "engines":{"node":">=20"}, "devDependencies":{"typescript":"^5", "@types/node":"^20"},
    })})
    put(tmp_path/".nvmrc", "v18.0.0")
    put(tmp_path/"node_modules/typescript/package.json", '{"version":"5.5.0"}')
    put(tmp_path/"node_modules/@types/node/package.json", '{"version":"18.1.0"}')
    report = environments.compare(session, scan(tmp_path, session))
    row = report["items"][0]["comparisons"][0]
    assert row["runtime"] == "unknown" and row["pin_status"] == "mismatch"
    assert row["matched"] == 1 and row["root"] == "web"


def test_other_language_pins_and_missing_folder(tmp_path):
    session = session_for(tmp_path, {})
    session.requirements.toolchains = [{"key":"ruby","constraint":">=3.2"}]
    put(tmp_path/".ruby-version", "3.3.1")
    item = environments.compare(session, scan(tmp_path, session))["items"][0]
    assert item["comparisons"][0]["pin_status"] == "match"
    assert item["comparisons"][0]["runtime"] == "unknown"
    assert scan(tmp_path/"missing", session)["notes"]
    assert setup_check.scan_environments("relative", {})["notes"]
    assert environments.compare(session, None)["notes"]


def test_github_destination_stays_separate(tmp_path, monkeypatch):
    store = FileStore(str(tmp_path/"sessions.json"))
    monkeypatch.setattr(service, "get_repo", lambda *a: {})
    monkeypatch.setattr(service, "get_tree", lambda *a: [{"type":"blob", "path":"requirements.txt"}])
    monkeypatch.setattr(service, "get_file_text", lambda *a,**kw: "demo>=1")
    monkeypatch.setattr(service.agents, "refine_requirements", lambda req,*a,**kw:req)
    monkeypatch.setattr(service.agents, "score_machine", lambda *a:Score(percent=81))
    folder = tmp_path/"target folder"
    put(folder/".venv/pyvenv.cfg", "version = 3.12.0")
    put(folder/".venv/Lib/site-packages/demo-1.1.dist-info/METADATA")
    created = service.create_session("demo/app",store=store,target_path=f'"{folder}"')
    saved = store.get(created.session_id)
    assert saved.source == "github" and saved.local_path is None and saved.target_path == str(folder)
    assert saved.to_public_dict()["environment_packages"]["python"] == ["demo"]
    service.ingest_results(saved.session_id, {"fingerprint":{"os":"Windows","python":"3.9.0"},
                                              "environments":scan(folder, saved)}, store)
    result = store.get(saved.session_id)
    assert result.environments["items"][0]["comparisons"][0]["matched"] == 1
    assert result.score.percent == 81 and result.fingerprint.python == "3.9.0"
