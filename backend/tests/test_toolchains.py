import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "agent"))
import setup_check
from shared.models import Fingerprint, Requirements
from shared.parse import parse_manifests
from shared.toolchains import compare, detect, satisfies
from shared import service
from shared.store import FileStore


@pytest.mark.parametrize("name,text,key,good,bad", [
    ("pom.xml", "<java.version>17</java.version>", "java", "21.0.1", "1.8.0"),
    ("build.gradle", "sourceCompatibility = JavaVersion.VERSION_17", "java", "17", "11"),
    ("go.mod", "module example\ngo 1.22.1", "go", "1.23.0", "1.21.0"),
    ("Cargo.toml", '[package]\nrust-version = "1.75"', "rustc", "1.80", "1.74"),
    ("app.csproj", "<TargetFramework>net8.0</TargetFramework>", "dotnet", "8.0.101", "7.0"),
    ("composer.json", '{"require":{"php":"^8.1"}}', "php", "8.2", "9.0"),
    ("Gemfile", "ruby '>= 3.2'", "ruby", "3.3", "2.7"),
    ("pubspec.yaml", "environment:\n  sdk: '>=3.1.0 <4.0.0'\n  flutter: '>=3.7.0'", "dart", "3.2", "4.0"),
    ("pubspec.yaml", "environment:\n  flutter: '>=3.7.0'", "flutter", "3.8", "3.0"),
    ("Package.swift", "// swift-tools-version: 5.9", "swift", "5.10", "5.8"),
    ("DESCRIPTION", "Package: app\nDepends: R (>= 4.1.0)", "r", "4.2", "4.0"),
    ("renv.lock", '{"R":{"Version":"4.4.0"}}', "r", "4.4", "4.3"),
])
def test_versions(name, text, key, good, bad):
    req = parse_manifests({name: text})
    for version, status in [(good, "ok"), (bad, "gap"), (None, "gap")]:
        rows = compare(req, Fingerprint(versions={key: version}))
        assert next(row for row in rows if row["key"] == key)["status"] == status


@pytest.mark.parametrize("file,key", [
    ("Main.java","java"), ("main.go","go"), ("main.rs","rustc"), ("app.c","c"),
    ("app.cpp","cpp"), ("Program.cs","dotnet"), ("app.php","php"), ("test.rb","ruby"),
    ("App.kt","kotlin"), ("main.dart","dart"), ("Main.swift","swift"), ("app.R","r"),
    ("app.ts","tsc"), ("app.js","node"), ("app.py","python"),
])
def test_source_only(file, key):
    req = detect(Requirements(), {}, [file, "vendor/noise.php"])
    assert req.runtime == ("node" if key == "tsc" else key)
    assert key in {req.runtime, *(t["key"] for t in req.toolchains)}


def test_cmake():
    req = parse_manifests({"CMakeLists.txt": "set(CMAKE_C_STANDARD 11)\nset(CMAKE_CXX_STANDARD 20)"})
    fp = Fingerprint(versions={"c": "gcc 12.0", "cpp": "clang++ 16.0", "c_standard":"yes", "cpp_standard":"no"})
    assert {r["need"]: r["status"] for r in compare(req, fp)} == {"C11":"ok", "C++20":"gap"}
    assert all(r["status"] == "warn" for r in compare(req, Fingerprint()))


def test_project_tools():
    req = parse_manifests({"build.gradle.kts": 'kotlin("jvm") version "2.0.1"\njvmToolchain(17)',
                           "package.json": '{"devDependencies":{"typescript":"^5.1"}}'})
    rows = compare(req, Fingerprint(versions={"java":"javac 21.0", "tsc":"5.2.0", "kotlin":None}))
    assert {r["key"]:r["status"] for r in rows} == {"tsc":"ok", "java":"ok", "kotlin":"warn"}
    assert satisfies("2.3", "unsupported") is None


def test_agent_only_probes_known_commands(monkeypatch):
    monkeypatch.setattr(setup_check, "resolve_cmd", lambda name: name)
    def run(args, **kwargs):
        assert args == ["go", "version"]
        return SimpleNamespace(returncode=0, stdout="go version go1.22.2 windows/amd64", stderr="")
    monkeypatch.setattr(setup_check.subprocess, "run", run)
    assert setup_check.toolchain_versions({"toolchains":[{"key":"go"}, {"key":"unknown"}]}) == {"go":"go 1.22.2"}


def test_local_end_to_end(tmp_path, monkeypatch):
    monkeypatch.setattr(service.agents, "refine_requirements", lambda req, *a, **kw: req)
    (tmp_path / "go.mod").write_text("go 1.22")
    (tmp_path / "App.kt").write_text("fun main() {}")
    files, paths = setup_check.collect_local_project(tmp_path)
    store = FileStore(str(tmp_path / "sessions.json"))
    session = service.create_local_intent(str(tmp_path), "abcdef", store=store)
    service.hydrate_local_session(session.session_id, files, paths, store)
    fp = {"os":"Windows","git":"git 2", "versions":{"go":"go 1.21", "kotlin":"kotlinc 2.0"}}
    service.ingest_results(session.session_id, {"fingerprint":fp}, store)
    saved = store.get(session.session_id)
    assert saved.score.blockers[0].id == "toolchain-go"
    assert saved.crash_preview["frames"][0]["status"] == "fail"
    assert len(saved.fingerprint.runtime_checks) == 2
    assert saved.score.percent <= 72


def test_github_nested_manifest(tmp_path, monkeypatch):
    files = {"server/Cargo.toml": 'rust-version = "1.75"', "server/src/main.rs": "fn main() {}"}
    monkeypatch.setattr(service, "get_repo", lambda *a: {"default_branch": "main"})
    monkeypatch.setattr(service, "get_tree", lambda *a: [{"type":"blob","path":p} for p in files])
    monkeypatch.setattr(service, "get_file_text", lambda owner, repo, path, ref: files[path])
    monkeypatch.setattr(service.agents, "refine_requirements", lambda req, *a, **kw: req)
    store = FileStore(str(tmp_path / "sessions.json"))
    session = service.create_session("owner/repo", store=store)
    assert session.status == "awaiting_agent"
    req = session.requirements
    assert req.runtime == "rustc" and req.runtime_constraint == "1.75"
    assert compare(req, Fingerprint())[0]["have"] == "Not checked"
    assert req.install_command is None and req.start_command is None


def test_flutter_does_not_require_every_desktop_compiler():
    files = {"pubspec.yaml":"environment:\n  sdk: ^3.3.0\ndependencies:\n  flutter:\n    sdk: flutter",
             "windows/CMakeLists.txt":"set(CMAKE_CXX_STANDARD 17)",
             "android/build.gradle":"sourceCompatibility = 17"}
    req = detect(Requirements(), files, ["ios/Runner/AppDelegate.swift", "lib/main.dart"])
    assert req.runtime == "flutter"
    assert {t["key"] for t in req.toolchains} == {"dart", "flutter"}


def test_unknown_constraints_and_kotlin_source():
    assert satisfies("3.4", ">=3.0 <4.0") is True
    assert satisfies("3.4", ">=3.0 <3.4") is False
    assert satisfies("3.4", "3.*") is None
    req = detect(Requirements(), {}, ["App.kt"])
    assert compare(req, Fingerprint(versions={"kotlin":None}))[0]["status"] == "gap"
    assert compare(req, Fingerprint(versions={"kotlin":"Version unknown"}))[0]["status"] == "warn"
