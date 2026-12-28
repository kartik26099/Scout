#!/usr/bin/env python3
"""Scout laptop agent (AWS Ship It) — stdlib only.

Runs on the DEVELOPER machine (never on Lambda):
  - Fingerprints OS / Python / Node / git / tools
  - Polls API Gateway with an agent code (Amplify HTTPS cannot call loopback)
  - Posts results for ScoreAgent; installs/boot only after UI approval

Served to users as GET {ApiBaseUrl}/agent.py
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

DEFAULT_API = os.environ.get("SETUP_CHECK_API", "__DEFAULT_API__")
if DEFAULT_API.startswith("__"):
    DEFAULT_API = "http://127.0.0.1:8787"

DEFAULT_AGENT_PORT = int(os.environ.get("SETUP_CHECK_AGENT_PORT", "9877"))

LOG_CAP = 8000
SERVICE_PORTS = {
    "postgres": 5432,
    "redis": 6379,
    "mongodb": 27017,
    "mongo": 27017,
    "mysql": 3306,
    "rabbitmq": 5672,
}
WINDOWS = os.name == "nt"

MANIFEST_CANDIDATES = [
    "scout.json",
    "requirements.txt",
    "pyproject.toml",
    "Pipfile",
    "Pipfile.lock",
    "package.json",
    "package-lock.json",
    "yarn.lock",
    "pnpm-lock.yaml",
    "Dockerfile",
    "docker-compose.yml",
    "docker-compose.yaml",
    ".python-version",
    ".nvmrc",
    ".node-version",
    ".env.example",
    ".env.sample",
    ".env.template",
    "go.mod",
    "Cargo.toml",
    "environment.yml",
    "environment.yaml",
    "setup.py",
    "setup.cfg",
    "poetry.lock",
    "uv.lock",
    "README.md",
    "readme.md",
    "README.rst",
    "manage.py",
    "main.py",
    "app.py",
    "server.js",
    "server.ts",
    "index.js",
    "index.ts",
]

SKIP_DIR_PARTS = {
    "node_modules",
    ".git",
    "dist",
    "build",
    "vendor",
    ".venv",
    "venv",
    "__pycache__",
    ".next",
    "coverage",
    "target",
    ".setup-check",
}


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv and argv[0] == "serve":
        return serve_main(argv[1:])

    parser = argparse.ArgumentParser(
        description="Fingerprint this machine and verify repo setup",
    )
    parser.add_argument(
        "session_id",
        nargs="?",
        help="Session id from the dashboard (omit when using --path)",
    )
    parser.add_argument(
        "--path",
        help="Local project folder to check (creates a session automatically)",
    )
    parser.add_argument("--api", default=DEFAULT_API, help="API base URL")
    parser.add_argument(
        "--install",
        action="store_true",
        help="Install dependencies in the selected destination, or temporarily for GitHub scans without a destination",
    )
    parser.add_argument(
        "--boot",
        action="store_true",
        help="Also boot the app after install (off by default — UI asks)",
    )
    parser.add_argument(
        "--skip-install",
        action="store_true",
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--skip-boot",
        action="store_true",
        help=argparse.SUPPRESS,
    )
    parser.add_argument("--install-timeout", type=int, default=180)
    parser.add_argument("--boot-wait", type=int, default=10)
    args = parser.parse_args(argv)

    api = args.api.rstrip("/")
    do_install = bool(args.install) and not args.skip_install
    do_boot = bool(args.boot) and not args.skip_boot
    if args.path:
        return run_local_folder_check(
            Path(args.path).expanduser().resolve(),
            api=api,
            skip_install=not do_install,
            skip_boot=not do_boot,
            install_timeout=args.install_timeout,
            boot_wait=args.boot_wait,
        )
    if not args.session_id:
        parser.error("session_id is required unless --path or 'serve' is used")
    return run_session_check(
        args.session_id,
        api=api,
        skip_install=not do_install,
        skip_boot=not do_boot,
        install_timeout=args.install_timeout,
        boot_wait=args.boot_wait,
    )


def run_session_check(
    session_id: str,
    *,
    api: str,
    skip_install: bool = True,
    skip_boot: bool = True,
    install_timeout: int = 180,
    boot_wait: int = 10,
    local_workdir: Path | None = None,
    target_approval: dict | None = None,
    via_http: bool = False,
) -> int:
    """Fingerprint this machine. Install/boot only run when skip_* is False (user approved)."""
    print("== Setup Readiness Agent ==")
    print(f"Session: {session_id}")
    print(f"API:     {api}")
    print("This reports YOUR laptop - not the AWS server.\n")
    if skip_install and skip_boot:
        print("Mode: fingerprint only (no installs unless you approve them in the UI)\n")

    try:
        session = api_get(f"{api}/sessions/{session_id}")
    except Exception as exc:
        print(f"Could not load session: {exc}", file=sys.stderr)
        return 1

    if session.get("status") == "error":
        print(f"Session is in error state: {session.get('error')}", file=sys.stderr)
        return 1

    req = session.get("requirements") or {}
    repo_url = session.get("repo_url") or session.get("repoUrl")
    persistent = session.get("source") == "github" and bool(session.get("target_path"))
    if target_approval is not None and (not persistent or
            target_approval.get("target_path") != session.get("target_path") or
            target_approval.get("repo_url") != repo_url):
        raise ValueError("Target or repository changed. Scan again before installing.")
    if persistent and via_http and not skip_install and not target_approval:
        raise ValueError("Use the target installation approval button.")
    local_path = session.get("local_path") or (str(local_workdir) if local_workdir else None)
    is_local = (session.get("source") == "local") or (
        local_path is not None and str(repo_url or "").startswith("local://")
    )

    # Preserve prior install/boot when this run only fingerprints or only boots.
    prev_install = session.get("install") or {
        "attempted": False,
        "ok": None,
        "exit_code": None,
        "logs": "",
        "diagnosis": None,
        "command": None,
    }
    prev_boot = session.get("boot") or {
        "attempted": False,
        "ok": None,
        "port": req.get("health_port"),
        "health": None,
        "logs": "",
        "command": None,
    }

    print("1/4 Fingerprinting this machine...")
    fingerprint = fingerprint_machine(req)
    selected_folder = session.get("target_path") or (local_path if is_local else None)
    if selected_folder and req.get("hardware", {}).get("disk_mb"):
        fingerprint["disk_mb"] = disk_mb(selected_folder)
    if is_local and local_path and "tsc" in fingerprint["versions"]:
        # A local TypeScript compiler takes precedence over a global installation.
        ts = Path(local_path) / "node_modules" / "typescript" / "package.json"
        try:
            if ts.is_file() and ts.stat().st_size < 100_000:
                version = json.loads(ts.read_text(encoding="utf-8"))["version"]
                if re.fullmatch(r"\d+\.\d+\.\d+", version):
                    fingerprint["versions"]["tsc"] = "local TypeScript " + version
        except (OSError, ValueError, TypeError, KeyError):
            pass
    _print_fingerprint(fingerprint)
    target = session.get("target_path") or (local_path if is_local else None)
    environment_report = None

    install = dict(prev_install)
    boot = dict(prev_boot)

    sandbox = None
    workdir: Path | None = Path(local_path) if (is_local and local_path) else None
    cleanup_sandbox = False
    probe: dict = {"imports": {}}
    try:
        if skip_install:
            print("\n2/4 Skipping dependency install (waiting for your approval in the UI)")
        elif persistent:
            print(f"Installing into {target}")
            install = install_target(session, install_timeout, (target_approval or {}).get("destination"))
            install["attempt_id"] = (target_approval or {}).get("attempt_id")
            boot = {"attempted": False, "ok": None}
            if install.get("destination"):
                print(f"Saved checkout: {install['destination']}")
            if not install["ok"]:
                print(_tail(install["logs"], 8))
        elif is_local:
            workdir = Path(local_path or local_workdir or ".")
            if not workdir.is_dir():
                install.update(
                    attempted=True,
                    ok=False,
                    logs=f"Local path does not exist: {workdir}",
                )
                print(f"\n2/4 Local path missing: {workdir}")
            else:
                print(f"\n2/4 Using local folder: {workdir}")
                print("3/4 Installing in a sandbox venv (never global)...")
                install = run_install(workdir, req, timeout=install_timeout)
                status = "ok" if install.get("ok") else "FAILED"
                print(f"    install: {status}")
                if install.get("ok") is False:
                    print(_tail(install.get("logs") or "", 8))
        elif not repo_url or str(repo_url).startswith("local://"):
            install["attempted"] = True
            install["ok"] = False
            install["logs"] = "Session has no cloneable repo_url"
            print("\n2/4 No repo URL on session - cannot clone")
        elif not fingerprint.get("git"):
            install["attempted"] = True
            install["ok"] = False
            install["logs"] = "git is not installed or not on PATH"
            print("\n2/4 git missing - cannot clone into a sandbox")
        else:
            print("\n2/4 Cloning into an isolated temp folder...")
            sandbox = tempfile.mkdtemp(prefix="setup-check-")
            cleanup_sandbox = True
            clone_logs, clone_ok = git_clone(repo_url, sandbox)
            if not clone_ok:
                install.update(
                    attempted=True,
                    ok=False,
                    exit_code=1,
                    logs=_cap(clone_logs),
                    command=f"git clone --depth 1 {repo_url}",
                )
                print("Clone failed.")
            else:
                workdir = Path(sandbox)
                print(f"    sandbox: {sandbox}")
                print("3/4 Installing in a sandbox (never global)...")
                install = run_install(workdir, req, timeout=install_timeout)
                status = "ok" if install.get("ok") else "FAILED"
                print(f"    install: {status}")
                if install.get("ok") is False:
                    print(_tail(install.get("logs") or "", 8))

        if skip_boot:
            print("\n4/4 Skipping boot (waiting for your approval in the UI)")
        elif persistent and install.get("ok"):
            try:
                checkout, verified = target_destination({**session, "install": install})
                if not verified:
                    raise ValueError("Saved checkout missing. Install it again before starting.")
                if req.get("runtime") == "python" and not (checkout / ".venv").exists() and (checkout / "backend/.venv").is_dir():
                    checkout = checkout / "backend"
                elif req.get("runtime") == "node" and not (checkout / "package.json").exists() and (checkout / "frontend/package.json").is_file():
                    checkout = checkout / "frontend"
                _safe_destination(checkout)
                boot = run_boot(checkout, req, wait=boot_wait, persistent=True)
            except (ValueError, OSError) as exc:
                boot = {"attempted": True, "ok": False, "logs": str(exc), "health": str(exc)}
        elif install.get("ok") and workdir is not None:
            print("\n4/4 Starting the app to verify it is actually alive...")
            boot = run_boot(workdir, req, wait=boot_wait)
            status = "alive" if boot.get("ok") else "did not respond"
            extra = boot.get("health") or (f"port {boot.get('port')}" if boot.get("port") else "")
            print(f"    boot: {status}" + (f" ({extra})" if extra else ""))
        elif install.get("ok") and workdir is None and not skip_install:
            print("\n4/4 Skipping boot (no working directory)")
        elif not install.get("ok"):
            print("\n4/4 Skipping boot because install did not succeed")
        else:
            # Boot approved but we need a workdir (re-clone for github sessions)
            if is_local and local_path:
                workdir = Path(local_path)
                print("\n4/4 Starting the app to verify it is actually alive...")
                boot = run_boot(workdir, req, wait=boot_wait)
            elif repo_url and not str(repo_url).startswith("local://") and fingerprint.get("git"):
                print("\n4/4 Re-cloning briefly to boot-verify...")
                sandbox = tempfile.mkdtemp(prefix="setup-check-boot-")
                cleanup_sandbox = True
                clone_logs, clone_ok = git_clone(repo_url, sandbox)
                if clone_ok:
                    workdir = Path(sandbox)
                    # Re-install quickly into sandbox so boot has deps
                    install = run_install(workdir, req, timeout=install_timeout)
                    if install.get("ok"):
                        boot = run_boot(workdir, req, wait=boot_wait)
                    else:
                        boot = {
                            "attempted": True,
                            "ok": False,
                            "port": req.get("health_port"),
                            "health": "Could not reinstall deps for boot check",
                            "logs": _cap(install.get("logs") or ""),
                            "command": req.get("start_command"),
                        }
                else:
                    boot = {
                        "attempted": True,
                        "ok": False,
                        "port": req.get("health_port"),
                        "health": "Clone failed before boot",
                        "logs": _cap(clone_logs),
                        "command": None,
                    }
            else:
                print("\n4/4 Skipping boot (cannot locate project files)")
    finally:
        if cleanup_sandbox and sandbox and os.path.isdir(sandbox):
            shutil.rmtree(sandbox, ignore_errors=True)

    # Future-crash dry-run: try importing inferred packages on THIS PC (no install).
    probe_dir = workdir
    if session.get("target_path"):
        print("   Target comparison uses metadata only.")
    elif probe_dir and probe_dir.is_dir():
        print("\n   Dry-running imports for crash timeline...")
        probe = probe_imports(probe_dir, req)
        ok_n = sum(1 for v in (probe.get("imports") or {}).values() if v is True)
        fail_n = sum(1 for v in (probe.get("imports") or {}).values() if v is False)
        print(f"   import probe: {ok_n} ok, {fail_n} missing")
    else:
        # Still probe global Python/Node site-packages for inferred package names
        print("\n   Dry-running imports against this PC (no project folder)...")
        probe = probe_imports(None, req)
        fail_n = sum(1 for v in (probe.get("imports") or {}).values() if v is False)
        if fail_n:
            print(f"   import probe: {fail_n} package(s) not importable on this PC")

    payload = {"fingerprint": fingerprint, "install": install, "boot": boot, "probe": probe}
    requested = session.get("environment_packages") or {}
    if target or any(requested.values()) or req.get("runtime") in ("python", "node"):
        environment_report = inventory_environments(target, requested, fingerprint, req)
        if persistent:
            try:
                destination, _ = target_destination({**session, "install": install})
                environment_report["destination"] = str(destination)
            except (OSError, ValueError) as exc:
                environment_report["destination_error"] = str(exc)
        payload["environments"] = environment_report
    print("\nPosting results to the dashboard...")
    try:
        result = api_post(f"{api}/sessions/{session_id}/results", payload)
    except Exception as exc:
        print(f"Failed to post results: {exc}", file=sys.stderr)
        return 1

    score = (result.get("score") or {}).get("percent")
    summary = (result.get("score") or {}).get("summary")
    if score is not None:
        print(f"\nReady: {score}%")
        if summary:
            print(f"  {summary}")
    crash = result.get("crash_preview") or {}
    if crash.get("summary"):
        print(f"\nFuture-crash preview: {crash.get('summary')}")
        for fr in (crash.get("frames") or [])[:8]:
            st = (fr.get("status") or "?").upper()
            print(f"  [{st}] #{fr.get('step')} {fr.get('title')}")
            if fr.get("would_see") and fr.get("status") == "fail":
                print(f"         would see: {fr.get('would_see')[:100]}")
    else:
        print("Results posted. Watch the dashboard for the score.")
    return 1 if persistent and not skip_install and not install.get("ok") else 0


def run_approved_action(
    session_id: str,
    *,
    api: str,
    action: str,
    blocker_id: str | None = None,
) -> dict:
    """Run one install/boot/tool action only after the user approved it in the UI."""
    action = (action or "").strip().lower()
    blocker_id = (blocker_id or action or "").strip()

    if action in {"deps", "dependencies", "install-unverified", "install-failed"} or blocker_id in {
        "install-unverified",
        "install-failed",
    }:
        code = run_session_check(session_id, api=api, skip_install=False, skip_boot=True, via_http=True)
        return {"ok": code == 0, "action": "deps"}

    if action in {"boot", "boot-unverified", "boot-failed"} or blocker_id in {
        "boot-unverified",
        "boot-failed",
        "boot-skipped",
    }:
        try:
            session = api_get(f"{api}/sessions/{session_id}")
        except Exception as exc:
            return {"ok": False, "action": "boot", "error": str(exc)}
        if not (session.get("install") or {}).get("ok"):
            return {
                "ok": False,
                "action": "boot",
                "error": "Approve project dependency install first, then boot.",
            }
        code = run_session_check(session_id, api=api, skip_install=True, skip_boot=False)
        return {"ok": code == 0, "action": "boot"}

    # System / service installs
    result = install_system_software(blocker_id or action)
    # Re-fingerprint after tool install (still no auto deps/boot)
    code = run_session_check(session_id, api=api, skip_install=True, skip_boot=True)
    return {"ok": result.get("ok") and code == 0, "action": blocker_id or action, "detail": result}


def install_system_software(blocker_id: str) -> dict:
    """Install one missing tool/service. Only called after explicit UI approval."""
    bid = (blocker_id or "").lower()
    cmd: list[str] | None = None
    shell = False

    if bid in {"git-missing"}:
        cmd = _pkg_install_cmd("Git.Git", "git")
    elif bid in {"python-missing", "python-mismatch"}:
        cmd = _pkg_install_cmd("Python.Python.3.12", "python@3.12")
    elif bid in {"node-missing", "node-mismatch"}:
        cmd = _pkg_install_cmd("OpenJS.NodeJS.LTS", "node@lts")
    elif bid in {"docker-missing"}:
        cmd = _pkg_install_cmd("Docker.DockerDesktop", "docker")
    elif bid in {"npm-missing"}:
        return {
            "ok": False,
            "logs": "npm ships with Node.js — approve the Node install instead.",
        }
    elif bid in {"pip-missing"}:
        cmd = [sys.executable, "-m", "ensurepip", "--upgrade"]
    elif bid in {"yarn-missing"}:
        cmd = ["npm", "install", "-g", "yarn"] if shutil.which("npm") else None
    elif bid in {"pnpm-missing"}:
        cmd = ["npm", "install", "-g", "pnpm"] if shutil.which("npm") else None
    elif bid.startswith("svc-"):
        svc = bid.split("-", 1)[-1]
        images = {
            "postgres": [
                "docker",
                "run",
                "-d",
                "--name",
                "setup-check-postgres",
                "-p",
                "5432:5432",
                "-e",
                "POSTGRES_PASSWORD=postgres",
                "postgres:16",
            ],
            "redis": [
                "docker",
                "run",
                "-d",
                "--name",
                "setup-check-redis",
                "-p",
                "6379:6379",
                "redis:7",
            ],
            "mongodb": [
                "docker",
                "run",
                "-d",
                "--name",
                "setup-check-mongo",
                "-p",
                "27017:27017",
                "mongo:7",
            ],
            "mysql": [
                "docker",
                "run",
                "-d",
                "--name",
                "setup-check-mysql",
                "-p",
                "3306:3306",
                "-e",
                "MYSQL_ROOT_PASSWORD=root",
                "mysql:8",
            ],
        }
        cmd = images.get(svc)
        if cmd and not shutil.which("docker"):
            return {"ok": False, "logs": "Docker is not installed. Approve docker-missing first."}
    elif bid.startswith("env-"):
        return {
            "ok": False,
            "logs": "Environment variables cannot be installed automatically — set them in a .env file.",
        }

    if not cmd:
        return {"ok": False, "logs": f"No automatic installer mapped for {blocker_id}"}

    print(f"$ {' '.join(cmd)}")
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=600, shell=shell)
        logs = (proc.stdout or "") + (proc.stderr or "")
        return {"ok": proc.returncode == 0, "logs": _cap(logs), "command": " ".join(cmd)}
    except Exception as exc:
        return {"ok": False, "logs": str(exc), "command": " ".join(cmd)}


def _pkg_install_cmd(winget_id: str, brew_formula: str) -> list[str] | None:
    if WINDOWS:
        if shutil.which("winget"):
            return [
                "winget",
                "install",
                "-e",
                "--id",
                winget_id,
                "--accept-package-agreements",
                "--accept-source-agreements",
            ]
        return None
    if shutil.which("brew"):
        return ["brew", "install", brew_formula]
    if shutil.which("apt-get") and brew_formula in {"git", "docker"}:
        pkg = "git" if brew_formula == "git" else "docker.io"
        return ["sudo", "apt-get", "install", "-y", pkg]
    return None


def run_local_folder_check(
    folder: Path,
    *,
    api: str,
    skip_install: bool = False,
    skip_boot: bool = False,
    install_timeout: int = 180,
    boot_wait: int = 10,
) -> int:
    if not folder.is_dir():
        print(f"Folder not found: {folder}", file=sys.stderr)
        return 1
    print("== Setup Readiness Agent (local folder) ==")
    print(f"Folder: {folder}")
    print(f"API:    {api}\n")

    files, tree_paths = collect_local_project(folder)
    print(f"Found {len(files)} manifest/source files ({len(tree_paths)} paths scanned)")
    try:
        session = api_post(
            f"{api}/sessions/local",
            {
                "local_path": str(folder),
                "files": files,
                "tree_paths": tree_paths[:2000],
            },
        )
    except Exception as exc:
        print(f"Could not create local session: {exc}", file=sys.stderr)
        return 1
    if session.get("status") == "error":
        print(f"Analyze failed: {session.get('error')}", file=sys.stderr)
        return 1
    session_id = session["session_id"]
    print(f"Session: {session_id}")
    return run_session_check(
        session_id,
        api=api,
        skip_install=skip_install,
        skip_boot=skip_boot,
        install_timeout=install_timeout,
        boot_wait=boot_wait,
        local_workdir=folder,
    )


def python_metadata(site: Path, wanted: set) -> tuple[dict, bool]:
    """Inventory distribution directory names without loading modules or .pth scripts."""
    versions = {}
    try:
        for index, entry in enumerate(site.iterdir()):
            if index >= 8000:
                return versions, False
            if not entry.name.endswith((".dist-info", ".egg-info")):
                continue
            stem = entry.name.rsplit(".", 1)[0]
            name, _, ver = stem.partition("-")
            name = re.sub(r"[-_.]+", "-", name.lower())
            if name not in wanted:
                continue
            parsed = ver if re.fullmatch(r"[0-9][0-9a-zA-Z.+!_-]{0,59}", ver) else None
            versions[name] = parsed if name not in versions or versions[name] == parsed else None
    except OSError:
        return versions, False
    return versions, True


def _local_directory(path: Path) -> bool:
    if not path.is_absolute() or ".." in path.parts or str(path).startswith(("\\\\", "//")):
        return False
    try:
        return path.is_dir() and not path.is_symlink() and not (
            WINDOWS and path.lstat().st_file_attributes & 0x400)
    except OSError:
        return False


def _managed_roots(home: Path):
    """Use the agent's own environment and manager registries, never server-supplied paths."""
    for key in ("VIRTUAL_ENV", "CONDA_PREFIX"):
        if os.getenv(key):
            yield Path(os.environ[key]), True
    if sys.base_prefix != sys.prefix or (Path(sys.prefix) / "conda-meta").is_dir():
        yield Path(sys.prefix), True
    try:
        with (home / ".conda" / "environments.txt").open(encoding="utf-8", errors="replace") as f:
            for i, line in enumerate(f):
                if i >= 100:
                    break
                if line.strip():
                    yield Path(line.strip()), False
    except OSError:
        pass
    cache = Path(os.getenv("XDG_CACHE_HOME", home / ".cache"))
    local = Path(os.getenv("LOCALAPPDATA", home / "AppData" / "Local"))
    parents = [home / ".virtualenvs", home / ".venvs", home / ".conda" / "envs",
               cache / "pypoetry" / "virtualenvs", local / "pypoetry" / "Cache" / "virtualenvs",
               home / "Library" / "Caches" / "pypoetry" / "virtualenvs",
               home / ".local" / "share" / "virtualenvs", home / ".pyenv" / "versions"]
    for base in (home / "miniconda3", home / "anaconda3", home / "miniforge3",
                 local / "miniconda3", local / "anaconda3"):
        yield base, False
        parents.append(base / "envs")
    for key in ("WORKON_HOME", "POETRY_VIRTUALENVS_PATH", "CONDA_ENVS_PATH", "SCOUT_ENV_ROOTS"):
        parents.extend(Path(p) for p in os.getenv(key, "").split(os.pathsep) if p)
    for parent in parents:
        if _local_directory(parent):
            yield parent, False
            try:
                for i, child in enumerate(parent.iterdir()):
                    if i >= 100:
                        break
                    yield child, False
            except OSError:
                continue


def _global_python_sites(home: Path):
    import site
    base = Path(sys.base_prefix)
    current = ".".join(map(str, sys.version_info[:3]))
    if not (base / "conda-meta").is_dir():
        for location in site.getsitepackages([str(base)]):
            path = Path(location)
            if path.name in ("site-packages", "dist-packages"):
                yield path, current, "Global Python"
    yield Path(site.getusersitepackages()), current, "User Python"
    # Locate additional installations by their metadata layouts, not by launching them.
    if WINDOWS:
        parent = Path(os.getenv("LOCALAPPDATA", home / "AppData" / "Local")) / "Programs" / "Python"
        for root in (parent, Path(os.getenv("ProgramFiles", "C:/Program Files"))):
            if _local_directory(root):
                for path in root.glob("Python*"):
                    m = re.fullmatch(r"Python\s*(\d)\.?(\d{1,2})", path.name)
                    if m and not (path / "pyvenv.cfg").exists():
                        yield path / "Lib" / "site-packages", ".".join(m.groups()), "Global Python"
    else:
        for lib in (Path("/usr/lib"), Path("/usr/local/lib"), home / ".local" / "lib"):
            for path in lib.glob("python3.*"):
                if re.fullmatch(r"python3\.\d+", path.name):
                    for leaf in ("site-packages", "dist-packages"):
                        yield path / leaf, path.name[6:], "User Python" if home in path.parents else "Global Python"


def _global_npm_roots(home: Path):
    # Use the configured global prefix, plus standard layouts for version managers.
    prefix = os.getenv("NPM_CONFIG_PREFIX") or os.getenv("npm_config_prefix")
    if prefix:
        yield Path(prefix) / ("node_modules" if WINDOWS else "lib/node_modules"), None
    npm = resolve_cmd("npm")
    if npm:
        try:
            proc = subprocess.run([npm, "root", "--global"], cwd=str(home), stdin=subprocess.DEVNULL,
                                  capture_output=True, text=True, timeout=5)
            if proc.returncode == 0 and proc.stdout.strip():
                yield Path(proc.stdout.strip().splitlines()[-1]), None
        except (OSError, ValueError, subprocess.TimeoutExpired):
            pass
    if WINDOWS:
        yield Path(os.getenv("APPDATA", home / "AppData/Roaming")) / "npm/node_modules", None
    else:
        yield Path("/usr/local/lib/node_modules"), None
        yield Path("/usr/lib/node_modules"), None
    nvm = Path(os.getenv("NVM_HOME", home / "AppData/Roaming/nvm")) if WINDOWS else (
        Path(os.getenv("NVM_DIR", home / ".nvm")) / "versions/node")
    if _local_directory(nvm):
        for entry in nvm.glob("v*"):
            if re.fullmatch(r"v\d+\.\d+\.\d+", entry.name):
                yield entry / ("node_modules" if WINDOWS else "lib/node_modules"), entry.name[1:]


_INVENTORY_KEY = os.urandom(32)


def _install_directory(directory, item):
    if item["kind"] in ("Python venv", "Conda"):
        version = re.match(r"\d+\.\d+", item.get("version") or "")
        if not version:
            return None
        directory = next((p for p in (directory / "Lib/site-packages",
                                       directory / "lib" / ("python" + version.group()) / "site-packages")
                          if p.is_dir()), None)
    if directory is None or not item.get("complete") or item["ecosystem"] not in ("python", "npm"):
        return None
    if item["ecosystem"] == "npm" and directory.name != "node_modules":
        return None
    if item["ecosystem"] == "python" and (directory.parent / "EXTERNALLY-MANAGED").exists():
        return None
    if any(not _local_directory(p) for p in (directory, *directory.parents)):
        return None
    return directory


def inventory_environments(target, requested, fingerprint, req, *, destinations=None):
    """Return relevant package versions only. Other package names stay on the laptop."""
    report = scan_environments(target, requested) if target else {"items": [], "notes": []}
    items = report["items"]
    notes = set(report["notes"])
    home = Path.home()
    seen = {}
    node = re.search(r"\d+\.\d+\.\d+", fingerprint.get("node") or "")
    node_version = node.group() if node else None
    for item in items:
        item["scope"] = "folder"
        seen[Path(target).expanduser() / item["location"]] = item
        if item["ecosystem"] == "npm" and item["complete"] and not item["version"]:
            item["version"] = node_version
            item["uses_path"] = bool(node_version)

    # Common working-directory project environments are useful without a target path.
    if not target:
        cwd = Path.cwd()
        for candidate in (cwd / ".venv", cwd / "venv", cwd / "backend" / ".venv",
                          cwd / "node_modules", cwd / "frontend" / "node_modules"):
            if not _local_directory(candidate):
                continue
            if candidate.name == "node_modules":
                if not requested.get("npm") and req.get("runtime") != "node":
                    continue
            elif not (candidate / "pyvenv.cfg").is_file() or not (
                    requested.get("python") or req.get("runtime") == "python"):
                continue
            scan = scan_environments(str(candidate), requested, max_depth=0)
            for entry in scan["items"]:
                entry.update(location="Agent cwd / " + candidate.relative_to(cwd).as_posix(), scope="working")
                if entry["ecosystem"] == "npm" and not entry["version"]:
                    entry.update(version=node_version, uses_path=bool(node_version))
                seen[candidate] = entry
                items.append(entry)
            notes.update(scan["notes"])
    wanted = set(requested.get("python", []))
    system = {}
    if wanted or req.get("runtime") == "python" or any(i["ecosystem"] == "python" for i in items):
        try:
            for directory, ver, kind in _global_python_sites(home):
                if directory in seen or not _local_directory(directory):
                    continue
                packages, complete = python_metadata(directory, wanted)
                entry = dict(kind=kind, ecosystem="python", location=f"{kind} {ver}", version=ver,
                             scope="global", packages=packages, complete=complete)
                if kind == "Global Python":
                    system.setdefault(ver, {}).update(packages)
                seen[directory] = entry
                items.append(entry)
                if len(items) >= 30:
                    notes.add("Additional global Python installations were skipped.")
                    break
            for directory, active in _managed_roots(home):
                if directory in seen:
                    if active:
                        seen[directory]["active"] = True
                    continue
                if len(items) >= 36:
                    notes.add("Managed environment limit reached.")
                    break
                if not _local_directory(directory) or not (
                    (directory / "pyvenv.cfg").is_file() or (directory / "conda-meta").is_dir()
                ):
                    continue
                scan = scan_environments(str(directory), requested, max_depth=0)
                for entry in scan["items"]:
                    if entry["ecosystem"] == "python":
                        entry.update(location=directory.name, scope="managed", active=active)
                        seen[directory] = entry
                        items.append(entry)
                notes.update(scan["notes"])
        except (OSError, ValueError):
            notes.add("Some Python environment locations were inaccessible.")
    for item in items:
        if item.get("inherits"):
            packages = system.get(item.get("version"))
            if packages is None:
                item["complete"] = False
                notes.add("An environment inherits packages from an unverified Python installation.")
            else:
                item["packages"] = {**packages, **item["packages"]}

    if requested.get("npm") or req.get("runtime") == "node":
        try:
            for directory, ver in _global_npm_roots(home):
                if len(items) >= 40:
                    notes.add("Additional global npm locations were skipped.")
                    break
                if directory in seen or not _local_directory(directory):
                    continue
                group = scan_environments(str(directory), requested, max_depth=0)
                for entry in group["items"]:
                    if entry["ecosystem"] != "npm":
                        continue
                    ordinal = 1 + sum(i["kind"] == "Global npm" for i in items)
                    entry.update(kind="Global npm", location=f"npm prefix {ordinal}",
                                 scope="global", version=ver or node_version)
                    seen[directory] = entry
                    items.append(entry)
                notes.update(group["notes"])
        except (OSError, ValueError):
            notes.add("Some global npm locations were inaccessible.")
    report["notes"] = sorted(notes)
    if not items:
        report["notes"].append("No environments found. Choose a project folder or configure SCOUT_ENV_ROOTS.")
    # Expose opaque handles. Only a fresh scan in this agent can resolve one to a path.
    for directory, item in seen.items():
        try:
            path = _install_directory(directory, item)
            if path is None:
                continue
            stat = path.stat()
            identity = str((path, stat.st_dev, stat.st_ino, item["kind"], item.get("version")))
            handle = hashlib.blake2s(identity.encode(), key=_INVENTORY_KEY, digest_size=16).hexdigest()
            item["env_id"] = handle
            if destinations is not None:
                destinations[handle] = path
        except OSError:
            continue
    report["inventory"] = True
    return report


def scan_environments(folder: str, requested: dict, *, max_depth: int = 2) -> dict:
    """Read package metadata under the selected directory, without running project code."""
    root = Path(folder.strip().strip('"'))
    results, notes = [], set()
    if ".." in root.parts or not root.is_absolute() or root == Path(root.anchor) or str(root).startswith(("\\\\", "//")):
        return {"items": [], "notes": ["Enter an absolute project folder path on this laptop."]}

    def linked(path):
        if path.is_symlink():
            return True
        if WINDOWS:
            try:
                return bool(path.lstat().st_file_attributes & 0x400)  # reparse point
            except FileNotFoundError:
                pass
        return False

    def safe(path):
        # Do not follow a repository link to another location on the laptop.
        current = root
        for part in path.relative_to(root).parts:
            current = current / part
            if linked(current):
                return False
        return True

    def read(path, size=32768):
        try:
            if safe(path) and path.is_file():
                with path.open("r", encoding="utf-8", errors="replace") as f:
                    return f.read(size)
        except OSError:
            notes.add("Some metadata files could not be read.")
        return ""

    def value(path, pattern):
        m = re.search(pattern, read(path), re.M | re.I)
        return m.group(1) if m else None

    def version(text):
        m = re.fullmatch(r"v?([0-9][0-9a-zA-Z.+_-]{0,59})", str(text).strip())
        return m.group(1) if m else None

    def info(path, size=32768):
        try:
            data = json.loads(read(path, size))
            return data if isinstance(data, dict) else {}
        except (ValueError, RecursionError):
            return {}

    def children(path, limit):
        if not safe(path) or not path.is_dir():
            return []
        found = []
        try:
            for child in path.iterdir():
                if len(found) >= limit:
                    notes.add("Scan limit reached. Some folders or packages were not inspected.")
                    break
                found.append(child)
        except OSError:
            notes.add("Some directories could not be read.")
        return found

    def add(path, eco, kind, runtime=None, packages=None, pin=None, complete=True):
        results.append(dict(location=path.relative_to(root).as_posix(), ecosystem=eco, kind=kind,
                            version=version(runtime), pin=version(pin), packages=packages or {},
                            complete=complete))

    try:
        if any(linked(p) for p in (*reversed(root.parents), root)) or not root.is_dir():
            return {"items": [], "notes": ["Folder missing, inaccessible or linked. Use its real path on the agent laptop."]}
        wanted = set(requested.get("python", []))
        if len(wanted) >= 500 or len(requested.get("npm", [])) >= 500:
            notes.add("Only the first 500 package names per ecosystem are inspected.")
        npm = {n for n in requested.get("npm", []) if re.fullmatch(r"(?:@[\w.-]+/)?[\w-][\w.-]*", n)}
        queue = [(root, 0)]
        visited = 0
        while queue and visited < 100 and len(results) < 20:
            base, depth = queue.pop(0)
            visited += 1
            cfg = base / "pyvenv.cfg"
            conda = base / "conda-meta"
            if (safe(cfg) and cfg.is_file()) or (safe(conda) and conda.is_dir()):
                py = value(cfg, r"^version(?:_info)?\s*=\s*(\d+\.\d+(?:\.\d+)?)")
                packages = {}
                complete = False
                if safe(conda) and conda.is_dir():
                    for entry in children(conda, 1500):
                        if entry.suffix == ".json":
                            parts = entry.stem.rsplit("-", 2)
                            if len(parts) == 3:
                                dist_name = re.sub(r"[-_.]+", "-", parts[0].lower())
                                if dist_name != "python" and dist_name not in wanted:
                                    continue
                            data = info(entry, 1024 * 1024)
                            if not data and len(parts) == 3:
                                data = {"name":parts[0], "version":parts[1]}
                            name = re.sub(r"[-_.]+", "-", str(data.get("name", "")).lower())
                            if name == "python":
                                py = data.get("version")
                            if name in wanted:
                                packages[name] = version(data.get("version"))
                    kind = "Conda"
                else:
                    kind = "Python venv"
                sites = [base / "Lib" / "site-packages"]
                if not sites[0].is_dir():
                    sites.extend(p / "site-packages" for p in children(base / "lib", 400)
                                 if re.fullmatch(r"python\d+\.\d+", p.name))
                for site in sites:
                    if not safe(site) or not site.is_dir():
                        continue
                    complete = True
                    entries, full = python_metadata(site, wanted)
                    packages.update(entries)
                    if not full:
                        complete = False
                        notes.add("Some Python package metadata could not be inspected.")
                python_pin = read(base / ".python-version")
                if base != root and not python_pin:
                    python_pin = read(base.parent / ".python-version")
                add(base, "python", kind, py, packages, python_pin, complete)
                if kind == "Python venv" and value(cfg, r"^include-system-site-packages\s*=\s*(true)"):
                    results[-1]["inherits"] = True
                continue
            modules = base if base.name == "node_modules" else base / "node_modules"
            installed = safe(modules) and modules.is_dir()
            node_pin = read(base / ".nvmrc") or read(base / ".node-version")
            if installed or node_pin:
                packages = {}
                if installed:
                    for name in sorted(npm)[:500]:
                        pkg = modules / name
                        if safe(pkg) and pkg.is_dir():
                            packages[name] = version(info(pkg / "package.json").get("version"))
                        elif not safe(pkg):
                            packages[name] = None
                node = info(modules / "node" / "package.json").get("version") if installed else None
                if node_pin and not version(node_pin):
                    notes.add("A Node version alias could not be compared without resolving its manager.")
                add(modules if installed else base, "npm", "Node modules" if installed else "Node version file",
                    node, packages, node_pin, installed)
                if modules == base:
                    continue
            for sub, eco, label, pin_file in (
                ("vendor/bundle", "ruby", "Bundler", ".ruby-version"),
                ("vendor/composer", "php", "Composer", ".php-version"),
                (".dart_tool", "dart", "Dart / Flutter", ".dart-version"),
                ("renv/library", "r", "R renv", ".R-version"),
                (".fvm", "flutter", "Flutter FVM", ".flutter-version"),
                (".gradle", "java", "Gradle", ".java-version"),
            ):
                directory = base / sub
                exists = safe(directory) and directory.is_dir()
                pin = read(base / pin_file)
                if exists or pin:
                    runtime = None
                    if eco == "dart" and exists:
                        config = info(directory / "package_config.json")
                        if config.get("generator") == "pub":
                            runtime = config.get("generatorVersion")
                            label = "Dart · pub generator"
                    if eco == "flutter" and exists:
                        pin = pin or info(directory / "fvm_config.json").get("flutterSdkVersion")
                    add(directory if exists else base, eco, label if exists else pin_file,
                        pin=pin or runtime, complete=False)
            for eco, filename in (("go", ".go-version"), ("swift", ".swift-version"),
                                  ("rustc", ".rust-version"), ("kotlin", ".kotlin-version")):
                pin = read(base / filename)
                if pin:
                    add(base, eco, filename, pin=pin, complete=False)
            sdk = info(base / "global.json").get("sdk")
            if isinstance(sdk, dict) and version(sdk.get("version")):
                add(base, "dotnet", ".NET SDK selection", pin=sdk["version"], complete=False)
            if depth < max_depth:
                for child in children(base, 250):
                    if child.name in SKIP_DIR_PARTS - {".venv", "venv"} or child.name in {
                        ".gradle", ".dart_tool", ".fvm", "renv", "Lib", "bin", "Scripts"
                    }:
                        continue
                    if not linked(child) and child.is_dir():
                        queue.append((child, depth + 1))
        if queue:
            notes.add("Search limited to 100 directories and 20 environments.")
    except (OSError, ValueError, RuntimeError):
        notes.add("The agent could not inspect part of this folder.")
    if not results and not notes:
        notes.add("No supported environment found here or within two folder levels.")
    return {"items": results, "notes": sorted(notes)}


def collect_local_project(folder: Path) -> tuple[dict[str, str], list[str]]:
    """Walk the whole project tree and collect manifests + key source files."""
    files: dict[str, str] = {}
    tree_paths: list[str] = []
    basename_hits = {
        "package.json",
        "requirements.txt",
        "pyproject.toml",
        "Pipfile",
        "Dockerfile",
        "docker-compose.yml",
        "docker-compose.yaml",
        ".env.example",
        ".env.sample",
        ".python-version",
        ".nvmrc",
        ".node-version",
        "go.mod",
        "Cargo.toml",
        "manage.py",
        "build.gradle.kts", ".java-version", "rust-toolchain.toml", "global.json",
        "composer.json", "Gemfile", ".ruby-version", "pubspec.yaml", "Package.swift",
        ".swift-version", "renv.lock", "DESCRIPTION", "tsconfig.json", "CMakeLists.txt",
        "pom.xml",
        "build.gradle",
    }

    for root, dirs, names in os.walk(folder):
        dirs[:] = [d for d in dirs if d not in SKIP_DIR_PARTS and not d.startswith(".")]
        rel_root = Path(root).relative_to(folder)
        for name in names:
            rel = str(rel_root / name).replace("\\", "/") if str(rel_root) != "." else name
            if any(part in SKIP_DIR_PARTS for part in rel.split("/")):
                continue
            tree_paths.append(rel)
            lower = name.lower()
            should_read = (
                name in MANIFEST_CANDIDATES or lower.endswith(".csproj")
                or lower in {b.lower() for b in basename_hits}
                or lower.endswith((".toml", ".yml", ".yaml"))
                and any(k in lower for k in ("docker", "compose", "environment"))
            )
            if should_read:
                try:
                    limit = 1_000_000 if name == "package-lock.json" else 20000
                    with (folder / rel).open(encoding="utf-8", errors="replace") as stream:
                        text = stream.read(limit)
                except Exception:
                    continue
                files[rel] = text
                # Keep real relative paths. Synthetic root aliases merge unrelated projects.
            elif name.endswith((".py", ".js", ".ts", ".tsx", ".jsx", ".mjs", ".cjs")) and rel.count("/") <= 3:
                if len([k for k in files if k.endswith((".py", ".js", ".ts", ".tsx", ".jsx"))]) < 60:
                    try:
                        text = (folder / rel).read_text(encoding="utf-8", errors="replace")[:4000]
                    except Exception:
                        continue
                    files[rel] = text
        if len(tree_paths) >= 2000:
            break

    for name in MANIFEST_CANDIDATES:
        direct = folder / name
        if direct.is_file():
            try:
                if name not in files:
                    with direct.open(encoding="utf-8", errors="replace") as stream:
                        files[name] = stream.read(1_000_000 if name == "package-lock.json" else 20000)
            except Exception:
                pass
    return files, tree_paths


def serve_main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Local agent sidecar for the dashboard")
    parser.add_argument("--port", type=int, default=DEFAULT_AGENT_PORT)
    parser.add_argument("--api", default=DEFAULT_API)
    parser.add_argument(
        "--code",
        default="",
        help="Agent code shown on the Amplify site (optional; auto-generated if omitted)",
    )
    args = parser.parse_args(argv)
    return run_sidecar(port=args.port, default_api=args.api.rstrip("/"), agent_code=args.code)


def missing_specs(eco, row):
    """Only registry requirements marked definitely absent can become command arguments."""
    if row["runtime"] in ("unknown", "mismatch") or row["pin_status"] == "mismatch":
        raise ValueError("Choose a compatible, verified runtime.")
    specs = {}
    for check in row["checks"]:
        if check["status"] != "missing":
            continue
        name, need = check["name"], check["need"]
        parts = need.split(" and ")
        if eco == "python":
            spec = "" if need == "any" else ",".join(parts)
            if (not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,213}", name)
                    or spec and not re.fullmatch(r"[<>=!~][a-zA-Z0-9.,+!*<>=~-]{0,250}", spec)):
                raise ValueError("Unsupported Python registry requirement.")
            specs[name] = name + spec
        elif eco == "npm":
            spec = " ".join(parts)
            if (not re.fullmatch(r"(?:@[a-z0-9][a-z0-9._-]*/)?[a-z0-9][a-z0-9._-]{0,213}", name)
                    or not re.fullmatch(r"[0-9vVxX*<>=^~|. -]{1,250}", spec)
                    or len(parts) > 1 and "|" in spec):
                raise ValueError("Unsupported npm registry requirement.")
            specs[name] = name + "@" + spec
        else:
            raise ValueError("Unsupported package manager.")
    return specs


def _stage_missing(stage, eco, version, specs):
    # Never execute the selected project's interpreter, configuration or install scripts.
    if eco == "python":
        cmd = [sys.executable, "-I", "-m", "pip", "--isolated", "install",
               "--disable-pip-version-check", "--no-input", "--only-binary=:all:",
               "--no-deps", "--no-compile", "--target", str(stage), "--python-version", version]
    else:
        npm = shutil.which("npm")
        if not npm:
            raise ValueError("Install npm first.")
        cmd = [npm]
        if WINDOWS:
            cli = Path(npm).parent / "node_modules/npm/bin/npm-cli.js"
            if not cli.is_file() or not shutil.which("node"):
                raise ValueError("Cannot locate the Node npm CLI.")
            cmd = [shutil.which("node"), str(cli)]
        (stage / "package.json").write_text('{"private":true}', encoding="utf8")
        cmd += ["install", "--prefix", str(stage), "--global=false", "--ignore-scripts",
                "--no-save", "--package-lock=false", "--legacy-peer-deps", "--no-bin-links",
                "--no-audit", "--no-fund"]
    env = {k:v for k,v in os.environ.items() if not k.upper().startswith(
        ("PIP_", "PYTHON", "NPM_CONFIG_", "NODE_OPTIONS"))}
    env["PIP_CONFIG_FILE"] = os.devnull
    proc = subprocess.run([*cmd, *specs.values()], cwd=stage, env=env,
                          capture_output=True, timeout=240, stdin=subprocess.DEVNULL)
    if proc.returncode:
        print(proc.stderr.decode(errors="replace")[-2000:], file=sys.stderr)
        raise ValueError("Package resolution failed. Check the agent terminal. No packages were copied.")


def install_missing(destination, eco, version, specs, recheck):
    """Stage externally and publish only new direct libraries, never replace existing paths."""
    if not specs:
        return
    with tempfile.TemporaryDirectory(prefix="scout-missing-") as tmp:
        stage = Path(tmp)
        _stage_missing(stage, eco, version, specs)
        if eco == "python":
            found, complete = python_metadata(stage, set(specs))
            if not complete or set(found) != set(specs):
                raise ValueError("The wheel metadata did not match the approved packages.")
            files = [(p, destination / p.name) for p in stage.iterdir()
                     if p.name not in ("bin", "Scripts", "__pycache__")]
        else:
            files = [(stage / "node_modules" / name, destination / name) for name in specs]
            for source, _ in files:
                if not _local_directory(source) or not (source / "package.json").is_file():
                    raise ValueError("A requested npm package was not staged.")
        recheck()
        for _, path in files:
            if path.parent != destination and os.path.lexists(path.parent) and not _local_directory(path.parent):
                raise ValueError("Linked or invalid npm scope directory.")
            if os.path.lexists(path):
                raise ValueError(f"{path.name} already exists. No packages were copied.")
        created = []
        try:
            for source, path in files:
                if path.parent != destination and not path.parent.exists():
                    path.parent.mkdir()
                    created.append(path.parent)
                if source.is_dir():
                    path.mkdir()
                    created.append(path)
                    shutil.copytree(source, path, dirs_exist_ok=True,
                                    ignore=shutil.ignore_patterns("node_modules") if eco == "npm" else None)
                else:
                    with source.open("rb") as src, path.open("xb") as out:
                        created.append(path)
                        shutil.copyfileobj(src, out)
        except Exception:
            for path in reversed(created):
                if path.parent == destination and path.name.startswith("@") and eco == "npm":
                    try:
                        path.rmdir()
                    except OSError:
                        pass
                elif path.is_dir():
                    shutil.rmtree(path)
                else:
                    path.unlink()
            raise


def environment_action(body, api, code, reviews):
    sid = body.get("session_id", "")
    handle = body.get("env_id", "")
    if not re.fullmatch("[a-f0-9]{32}", sid) or not re.fullmatch("[a-f0-9]{32}", handle):
        raise ValueError("Invalid scan or environment. Scan again.")
    url = f"{api}/sessions/{sid}"
    session = api_get(url)
    if session.get("status") != "complete" or session.get("agent_code") not in (code, None, ""):
        raise ValueError("This scan is not paired to this agent.")
    if api.startswith("https:") and session.get("agent_code") != code:
        raise ValueError("Link this laptop and scan again.")
    target = session.get("target_path") or (session.get("local_path") if session.get("source") == "local" else None)
    requested = session.get("environment_packages") or {}
    root = body.get("root")
    scanned = (session.get("environments") or {}).get("items", [])
    if not any(item.get("env_id") == handle for item in scanned):
        raise ValueError("Select an environment from this scan.")

    def snapshot(save=False):
        paths = {}
        fingerprint = dict(session.get("fingerprint") or {})
        if requested.get("npm"):
            fingerprint["node"] = cmd_version(["node", "--version"])
        raw = inventory_environments(target, requested, fingerprint,
                                     session.get("requirements") or {}, destinations=paths)
        if handle not in paths:
            raise ValueError("Environment changed or agent restarted. Run a new scan.")
        report = api_post(url + "/inventory", dict(agent_code=session.get("agent_code"),
                                                    inventory=raw, save=save, env_id=handle, root=root))
        return paths[handle], report

    def plan():
        path, report = snapshot()
        item = next((i for i in report["items"] if i.get("env_id") == handle), None)
        row = next((r for r in (item or {}).get("comparisons", []) if r["root"] == root), None)
        if not row:
            raise ValueError("Project or environment changed. Scan again.")
        specs = missing_specs(item["ecosystem"], row)
        return dict(session_id=sid, env_id=handle, root=root, path=str(path), specs=specs,
                    version=item["version"], ecosystem=item["ecosystem"], scope=item["scope"])

    if body.get("action") == "review":
        selection = plan()
        ticket = secrets_token(16)
        for key, (created, previous) in list(reviews.items()):
            if time.monotonic() - created > 300 or (previous["session_id"], previous["root"],
                    previous["ecosystem"]) == (sid, root, selection["ecosystem"]):
                reviews.pop(key)
        reviews[ticket] = (time.monotonic(), selection)
        return dict(ticket=ticket, **selection)
    if body.get("action") != "install" or body.get("approved") is not True:
        raise ValueError("Explicit approval required.")
    timestamp, approved = reviews.pop(body.get("ticket"), (0, None))
    if not approved or time.monotonic() - timestamp > 300:
        raise ValueError("Review expired. Review the missing packages again.")

    def recheck():
        if plan() != approved:
            raise ValueError("Environment or missing dependencies changed. Review again.")

    recheck()
    install_missing(Path(approved["path"]), approved["ecosystem"], approved["version"],
                    approved["specs"], recheck)
    try:
        _, report = snapshot(save=True)
    except Exception as exc:
        raise ValueError("Packages copied. Refresh failed, run a new scan before retrying.") from exc
    return {"report": report}


def run_sidecar(*, port: int, default_api: str, agent_code: str = "") -> int:
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    jobs: dict[str, str] = {}
    lock = threading.Lock()
    code = (agent_code or "").strip().lower() or secrets_token(4)
    stop = threading.Event()
    server_holder: dict = {"server": None}
    environment_lock = threading.Lock()
    reviews = {}

    def poll_cloud() -> None:
        """Amplify cannot call localhost (Chrome loopback block). We poll the API instead."""
        print(f"\n{'=' * 56}")
        print(f"  Scout laptop agent")
        print(f"  AGENT CODE  →  {code}")
        print(f"  Leave this window open. Stop anytime from the website.")
        print(f"{'=' * 56}\n")
        # Fingerprint once at start so UI can show live PC tools before any check.
        try:
            live_fp = fingerprint_machine({})
            _print_fingerprint(live_fp)
        except Exception as exc:
            live_fp = {"os": platform.system(), "python": f"Python {sys.version_info[0]}.{sys.version_info[1]}", "error": str(exc)}
            sys.stderr.write(f"[agent] initial fingerprint failed: {exc}\n")
        while not stop.is_set():
            try:
                hb = api_post(
                    f"{default_api}/agent/heartbeat",
                    {
                        "code": code,
                        "fingerprint": {
                            "os": live_fp.get("os"),
                            "arch": live_fp.get("arch"),
                            "python": live_fp.get("python"),
                            "node": live_fp.get("node"),
                            "npm": live_fp.get("npm"),
                            "pip": live_fp.get("pip"),
                            "git": live_fp.get("git"),
                            "tools": (live_fp.get("tools") or [])[:12],
                        },
                    },
                )
                if isinstance(hb, dict) and hb.get("stop"):
                    print("\n[agent] Stop requested from Scout UI — shutting down.")
                    stop.set()
                    srv = server_holder.get("server")
                    if srv is not None:
                        threading.Thread(target=srv.shutdown, daemon=True).start()
                    break
            except Exception as exc:
                sys.stderr.write(f"[agent] heartbeat failed: {exc}\n")
            try:
                pending = api_get(f"{default_api}/agent/pending?code={code}")
                sessions = pending.get("sessions") or []
            except Exception as exc:
                sys.stderr.write(f"[agent] poll failed: {exc}\n")
                sessions = []
            for row in sessions:
                if stop.is_set():
                    break
                sid = (row.get("session_id") or "").strip()
                if not sid:
                    continue
                with lock:
                    if jobs.get(sid) == "running":
                        continue
                    jobs[sid] = "running"
                print(f"[agent] cloud job → session {sid[:8]}…")
                try:
                    local_path = (row.get("local_path") or "").strip()
                    workdir = Path(local_path).expanduser() if local_path else None
                    if row.get("needs_hydrate") and workdir and workdir.is_dir():
                        print(f"[agent] reading local folder {workdir}")
                        files, tree_paths = collect_local_project(workdir.resolve())
                        api_post(
                            f"{default_api}/sessions/{sid}/hydrate",
                            {"files": files, "tree_paths": tree_paths[:2000]},
                        )
                    elif row.get("needs_hydrate") and local_path:
                        raise FileNotFoundError(f"folder not found on this PC: {local_path}")
                    run_session_check(
                        sid,
                        api=default_api,
                        skip_install=True,
                        skip_boot=True,
                        local_workdir=workdir.resolve() if workdir and workdir.is_dir() else None,
                    )
                    # Refresh live fingerprint after a job (tools may have been installed).
                    try:
                        live_fp = fingerprint_machine({})
                    except Exception:
                        pass
                    with lock:
                        jobs[sid] = "done"
                except Exception as exc:
                    with lock:
                        jobs[sid] = f"error: {exc}"
                    sys.stderr.write(f"[agent] job error: {exc}\n")
            if not stop.is_set():
                stop.wait(3.0)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *a) -> None:  # noqa: N802
            sys.stderr.write("[agent] " + (fmt % a) + "\n")

        def _cors(self) -> None:
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "GET,POST,OPTIONS")
            self.send_header(
                "Access-Control-Allow-Headers",
                "Content-Type, Access-Control-Request-Private-Network",
            )
            self.send_header("Access-Control-Allow-Private-Network", "true")

        def _json(self, code: int, body: dict) -> None:
            raw = json.dumps(body).encode("utf-8")
            self.send_response(code)
            self._cors()
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_OPTIONS(self) -> None:  # noqa: N802
            self.send_response(204)
            self._cors()
            self.end_headers()

        def do_GET(self) -> None:  # noqa: N802
            if self.path.split("?")[0] in {"/", "/health"}:
                self._json(
                    200,
                    {"ok": True, "service": "setup-check-agent", "port": port, "code": code},
                )
                return
            self._json(404, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b"{}"
            try:
                body = json.loads(raw.decode("utf-8") or "{}")
            except json.JSONDecodeError:
                self._json(400, {"error": "invalid json"})
                return
            path = self.path.split("?")[0]
            if path in {"/run", "/local", "/approve"}:
                origin = self.headers.get("Origin")
                if origin and origin not in {default_api, "http://127.0.0.1:5173", "http://localhost:5173"}:
                    self._json(403, {"error": "Use the paired Scout website."})
                    return
            if path == "/run":
                session_id = (body.get("session_id") or body.get("sessionId") or "").strip()
                api = (body.get("api") or default_api).rstrip("/")
                skip_install = body.get("skip_install", True)
                skip_boot = body.get("skip_boot", True)
                if "install" in body:
                    skip_install = not bool(body.get("install"))
                if "boot" in body:
                    skip_boot = not bool(body.get("boot"))
                if not session_id:
                    self._json(400, {"error": "session_id required"})
                    return
                with lock:
                    if jobs.get(session_id) == "running":
                        self._json(202, {"status": "already_running", "session_id": session_id})
                        return
                    jobs[session_id] = "running"

                def _job() -> None:
                    try:
                        run_session_check(
                            session_id,
                            api=api,
                            skip_install=bool(skip_install),
                            skip_boot=bool(skip_boot),
                            via_http=True,
                        )
                        with lock:
                            jobs[session_id] = "done"
                    except Exception as exc:
                        with lock:
                            jobs[session_id] = f"error: {exc}"

                threading.Thread(target=_job, daemon=True).start()
                self._json(202, {"status": "started", "session_id": session_id, "mode": "fingerprint"})
                return

            if path == "/environment-packages":
                allowed = {default_api}
                if default_api.startswith(("http://127.0.0.1:", "http://localhost:")):
                    allowed.update({"http://127.0.0.1:5173", "http://localhost:5173"})
                if (self.headers.get("Origin") not in allowed or not isinstance(body, dict)
                        or self.headers.get_content_type() != "application/json"):
                    self._json(403, {"error": "Use the paired Scout website."})
                    return
                if not environment_lock.acquire(blocking=False):
                    self._json(409, {"error": "Another package operation is in progress."})
                    return
                try:
                    self._json(200, environment_action(body, default_api, code, reviews))
                except Exception as exc:
                    self._json(400, {"error": str(exc)})
                finally:
                    environment_lock.release()
                return

            if path == "/approve-target":
                origin = self.headers.get("Origin")
                allowed = {default_api}
                if default_api.startswith(("http://127.0.0.1:", "http://localhost:")):
                    allowed.update({"http://127.0.0.1:5173", "http://localhost:5173"})
                if (origin and origin not in allowed) or self.headers.get_content_type() != "application/json":
                    self._json(403, {"error": "Use the paired Scout website."})
                    return
                sid = str(body.get("session_id", ""))
                attempt = str(body.get("attempt_id", ""))
                if (body.get("approved") is not True or not re.fullmatch(r"[a-f0-9]{32}", sid)
                        or not re.fullmatch(r"[a-f0-9-]{36}", attempt)):
                    self._json(400, {"error": "Missing install approval or invalid session."})
                    return
                key = "target:" + sid
                with lock:
                    if jobs.get(key) == "running":
                        self._json(409, {"error": "Installation already running for this session."})
                        return
                    jobs[key] = "running"
                try:
                    # The agent uses its own configured API and verifies the approved selection.
                    approved_session = api_get(f"{default_api}/sessions/{sid}")
                    if (approved_session.get("agent_code") and default_api.startswith("https:")
                            and approved_session["agent_code"] != code):
                        raise ValueError("This scan belongs to another agent. Reconnect and scan again.")
                    if (approved_session.get("target_path") != body.get("target_path")
                            or approved_session.get("repo_url") != body.get("repo_url")
                            or approved_session.get("source") != "github"
                            or not approved_session.get("target_path")):
                        raise ValueError("The selected repository or destination changed. Scan again.")
                    dest, _ = target_destination(approved_session)
                    if str(dest) != body.get("destination"):
                        raise ValueError("The installation path changed. Please run a fresh scan.")
                except Exception as exc:
                    with lock:
                        jobs.pop(key, None)
                    self._json(400, {"error": str(exc)})
                    return

                def _target_job() -> None:
                    try:
                        run_session_check(sid, api=default_api, skip_install=False, skip_boot=True,
                                          via_http=True, target_approval=body)
                    except Exception as exc:
                        print(f"Target install failed: {exc}", file=sys.stderr)
                    finally:
                        with lock:
                            jobs.pop(key, None)

                threading.Thread(target=_target_job, daemon=True).start()
                self._json(202, {"status":"started", "attempt_id":attempt})
                return

            if path == "/approve":
                session_id = (body.get("session_id") or body.get("sessionId") or "").strip()
                api = (body.get("api") or default_api).rstrip("/")
                action = (body.get("action") or body.get("blocker_id") or "").strip()
                if not session_id or not action:
                    self._json(400, {"error": "session_id and action/blocker_id required"})
                    return
                if not body.get("approved", True):
                    self._json(200, {"ok": True, "skipped": True, "action": action})
                    return
                job_key = f"{session_id}:{action}"
                with lock:
                    if jobs.get(job_key) == "running":
                        self._json(202, {"status": "already_running", "action": action})
                        return
                    jobs[job_key] = "running"

                def _approve_job() -> None:
                    try:
                        run_approved_action(session_id, api=api, action=action, blocker_id=action)
                        with lock:
                            jobs[job_key] = "done"
                    except Exception as exc:
                        with lock:
                            jobs[job_key] = f"error: {exc}"

                threading.Thread(target=_approve_job, daemon=True).start()
                self._json(202, {"status": "started", "session_id": session_id, "action": action})
                return

            if path == "/local":
                folder = (body.get("path") or body.get("local_path") or "").strip()
                api = (body.get("api") or default_api).rstrip("/")
                skip_install = body.get("skip_install", True)
                skip_boot = body.get("skip_boot", True)
                if "install" in body:
                    skip_install = not bool(body.get("install"))
                if "boot" in body:
                    skip_boot = not bool(body.get("boot"))
                if not folder:
                    self._json(400, {"error": "path required"})
                    return
                target = Path(folder).expanduser()
                if not target.is_dir():
                    self._json(400, {"error": f"folder not found: {folder}"})
                    return
                try:
                    files, tree_paths = collect_local_project(target.resolve())
                    payload = {
                        "local_path": str(target.resolve()),
                        "files": files,
                        "tree_paths": tree_paths[:2000],
                        "agent_code": code,
                    }
                    session = api_post(f"{api}/sessions/local", payload)
                except Exception as exc:
                    self._json(502, {"error": str(exc)})
                    return
                if session.get("status") == "error":
                    self._json(502, session)
                    return
                sid = session["session_id"]

                def _continue() -> None:
                    run_session_check(
                        sid,
                        api=api,
                        skip_install=bool(skip_install),
                        skip_boot=bool(skip_boot),
                        local_workdir=target.resolve(),
                        via_http=True,
                    )

                threading.Thread(target=_continue, daemon=True).start()
                self._json(
                    202,
                    {
                        "status": "started",
                        "session": session,
                        "session_id": sid,
                        "mode": "fingerprint",
                    },
                )
                return

            self._json(404, {"error": "not found"})

    threading.Thread(target=poll_cloud, daemon=True).start()
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server_holder["server"] = server
    print(f"Scout agent listening on http://127.0.0.1:{port}")
    print(f"Cloud API: {default_api}")
    print("Stop from the website with “Stop laptop agent”, or press Ctrl+C here.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        stop.set()
        print("\nAgent stopped.")
        return 0
    print("\nAgent stopped.")
    return 0


def secrets_token(nbytes: int = 4) -> str:
    import secrets

    return secrets.token_hex(nbytes)


def probe_imports(workdir: Path | None, req: dict) -> dict:
    """Dry-run third-party imports on THIS PC to feed the future-crash timeline.

    Does not install anything. Uses package names from requirements.packages,
    or scans a few source files when a workdir is present.
    """
    runtime = (req.get("runtime") or "").lower()
    packages = [str(p) for p in (req.get("packages") or []) if p]
    if runtime and runtime not in ("python", "node"):
        return {"imports": {}, "runtime": runtime}
    if workdir and workdir.is_dir() and not packages:
        packages = _scan_packages_from_folder(workdir, runtime)
    packages = packages[:12]
    results: dict[str, bool | None] = {}
    if not packages:
        return {"imports": results, "runtime": runtime or None}

    if runtime == "python" or (not runtime and packages):
        for pkg in packages:
            mod = _pip_to_import(pkg)
            results[pkg] = _can_import_python(mod, workdir)
    if runtime == "node":
        for pkg in packages:
            results[pkg] = _can_resolve_node(pkg, workdir)
    return {"imports": results, "runtime": runtime or None}


def _pip_to_import(pkg: str) -> str:
    mapping = {
        "scikit-learn": "sklearn",
        "opencv-python": "cv2",
        "Pillow": "PIL",
        "PyYAML": "yaml",
        "beautifulsoup4": "bs4",
        "python-dotenv": "dotenv",
        "Flask-SQLAlchemy": "flask_sqlalchemy",
        "Flask-Cors": "flask_cors",
        "djangorestframework": "rest_framework",
        "python-jose": "jose",
        "PyJWT": "jwt",
        "pycryptodome": "Crypto",
    }
    if pkg in mapping:
        return mapping[pkg]
    return pkg.replace("-", "_").split("[")[0]


def _can_import_python(mod: str, workdir: Path | None) -> bool:
    code = f"import {mod}"
    cmd = [sys.executable, "-c", code]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=8,
            cwd=str(workdir) if workdir and workdir.is_dir() else None,
        )
        return proc.returncode == 0
    except Exception:
        return False


def _can_resolve_node(pkg: str, workdir: Path | None) -> bool | None:
    node = shutil.which("node") or shutil.which("node.exe")
    if not node:
        return False
    # Prefer project node_modules when present
    script = f"try{{require.resolve({json.dumps(pkg)}); process.exit(0)}}catch(e){{process.exit(1)}}"
    cwd = str(workdir) if workdir and workdir.is_dir() else None
    try:
        proc = subprocess.run(
            [node, "-e", script],
            capture_output=True,
            text=True,
            timeout=8,
            cwd=cwd,
        )
        if proc.returncode == 0:
            return True
        # Also try without local folder (global) — still False means missing for student
        return False
    except Exception:
        return None


def _scan_packages_from_folder(folder: Path, runtime: str) -> list[str]:
    names: set[str] = set()
    patterns = ("*.py",) if runtime == "python" else ("*.js", "*.ts", "*.tsx", "*.jsx", "*.mjs", "*.py")
    files: list[Path] = []
    for pat in patterns:
        files.extend(list(folder.glob(pat))[:6])
        files.extend(list(folder.glob(f"src/{pat}"))[:4])
    std = {
        "os", "sys", "re", "json", "time", "datetime", "pathlib", "typing", "collections",
        "asyncio", "logging", "subprocess", "flask",  # flask kept as package
    }
    # Actually flask is NOT stdlib — remove it
    std.discard("flask")
    py_from = __import__("re").compile(
        r"^\s*(?:from\s+([a-zA-Z_][\w.]*)\s+import|import\s+([a-zA-Z_][\w.]*))",
        __import__("re").MULTILINE,
    )
    for fp in files[:12]:
        try:
            text = fp.read_text(encoding="utf-8", errors="ignore")[:5000]
        except OSError:
            continue
        if fp.suffix == ".py":
            for m in py_from.finditer(text):
                mod = (m.group(1) or m.group(2) or "").split(".")[0]
                if mod and mod not in std and not mod.startswith("_"):
                    names.add(mod)
    return sorted(names)[:12]


# Only locally defined executables and flags may be used for a toolchain probe.
VERSION_COMMANDS = {
    "java": ("javac -version",), "go": ("go version",), "rustc": ("rustc --version",),
    "dotnet": ("dotnet --version",), "php": ("php -n --version",), "ruby": ("ruby --version",),
    "kotlin": ("kotlinc -version",), "dart": ("dart --version",),
    "flutter": ("flutter --version --machine",), "swift": ("swift --version",),
    "r": ("Rscript --version", "R --version"), "tsc": ("tsc --version",),
    "c": ("gcc --version", "clang --version", "cc --version", "cl"),
    "cpp": ("g++ --version", "clang++ --version", "c++ --version", "cl"),
}


def toolchain_versions(req: dict) -> dict:
    versions = {}
    for item in req.get("toolchains") or []:
        key = item.get("key")
        if key not in VERSION_COMMANDS or key in versions:
            continue
        versions[key] = None
        for command in VERSION_COMMANDS[key]:
            args = command.split()
            exe = resolve_cmd(args[0])
            if not exe:
                continue
            versions[key] = "Version unknown"
            try:
                proc = subprocess.run([exe, *args[1:]], capture_output=True, text=True,
                                      encoding="utf-8", errors="replace", timeout=12,
                                      stdin=subprocess.DEVNULL)
                text = proc.stdout + "\n" + proc.stderr
                if proc.returncode and args[0] != "cl":
                    continue
                if key == "flutter":
                    text = json.loads(proc.stdout)["frameworkVersion"]
                if key == "kotlin":
                    text = next((s for s in text.splitlines() if "kotlinc" in s), "")
                line = next((s for s in text.splitlines() if re.search(r"\d+\.\d+", s)), "")
                match = re.search(r"\d+(?:\.\d+){1,2}", line)
                if not match:
                    continue
                versions[key] = args[0] + " " + match.group()
                std = item.get("constraint")
                if key in ("c", "cpp") and std in ("89", "90", "99", "98", "03", "11", "14", "17", "20", "23", "26") and args[0] != "cl":
                    lang = "c" if key == "c" else "c++"
                    check = subprocess.run([exe, "-x", lang, "-std=" + lang + std,
                                            "-fsyntax-only", "-"], input="int main(void){return 0;}",
                                           text=True, capture_output=True, timeout=5)
                    versions[key + "_standard"] = "no" if check.returncode else "yes"
                break
            except (OSError, subprocess.TimeoutExpired, ValueError, KeyError, TypeError):
                continue
    return versions


def hardware_facts(req):
    """Probe only explicitly requested capabilities using fixed local tools."""
    hw = req.get("hardware") or {}
    facts = {}
    port = req.get("health_port")
    if type(port) is int and 0 < port <= 65535:
        facts["port_free"] = not port_open(port)
    if hw.get("nvidia_gpu") or hw.get("vram_mb"):
        try:
            result = subprocess.run(["nvidia-smi", "--query-gpu=memory.total", "--format=csv,noheader,nounits"],
                                    timeout=5, capture_output=True, text=True, check=True)
            sizes = [int(s) for s in result.stdout.splitlines() if s.strip().isdigit()]
            if sizes:
                facts.update(nvidia_gpu=True, vram_mb=max(sizes))
        except (OSError, subprocess.SubprocessError):
            pass
    if hw.get("cuda"):
        try:
            result = subprocess.run(["nvcc", "--version"], timeout=5, capture_output=True, text=True, check=True)
            version = re.search(r"release (\d+\.\d+)", result.stdout)
            if version:
                facts["cuda"] = version.group(1)
        except (OSError, subprocess.SubprocessError):
            pass
    if hw.get("libraries"):
        from ctypes.util import find_library
        facts["libraries"] = {}
        for name in hw["libraries"][:12]:
            if isinstance(name, str) and re.fullmatch(r"[A-Za-z]\w{0,39}", name):
                try:
                    facts["libraries"][name] = bool(find_library(name))
                except OSError:
                    pass
    return facts


def fingerprint_machine(req: dict) -> dict:
    _refresh_host_path()
    python_ver = (
        cmd_version([sys.executable, "--version"])
        or f"Python {'.'.join(map(str, sys.version_info[:3]))}"
    )
    # Also surface the `py` launcher version when present (common on Windows).
    py_launcher = cmd_version(["py", "-3", "--version"]) or cmd_version(["py", "--version"])
    if py_launcher and py_launcher not in (python_ver or ""):
        python_ver = f"{python_ver} (py: {py_launcher})"

    node = cmd_version(["node", "--version"])
    npm = cmd_version(["npm", "--version"]) or cmd_version(["npm.cmd", "--version"])
    if not npm and (node or resolve_cmd("npm")):
        npm = cmd_version(["npm", "--version"]) or ("available" if resolve_cmd("npm") else None)

    tools = []
    for name in (
        "git",
        "docker",
        "pip",
        "pip3",
        "uv",
        "bun",
        "mvn",
        "gradle",
        "npm",
        "yarn",
        "pnpm",
        "poetry",
        "pipenv",
        "conda",
        "java",
        "go",
        "rustc",
        "pyenv",
        "nvm",
        "corepack",
        "py",
    ):
        if resolve_cmd(name) or (name == "git" and _git_fallback_path()):
            tools.append(name)

    env_required = list(req.get("env_vars") or [])
    present = [n for n in env_required if os.environ.get(n)]
    missing = [n for n in env_required if n not in present]

    running, svc_missing = [], []
    for svc in req.get("services") or []:
        port = SERVICE_PORTS.get(str(svc).lower())
        if not port:
            continue
        if port_open(port):
            running.append(svc)
        else:
            svc_missing.append(svc)

    git_ver = cmd_version(["git", "--version"])
    if not git_ver:
        git_bin = _git_fallback_path()
        if git_bin:
            git_ver = cmd_version([git_bin, "--version"])

    pip_ver = (
        cmd_version([sys.executable, "-m", "pip", "--version"])
        or cmd_version(["pip", "--version"])
        or cmd_version(["pip3", "--version"])
        or cmd_version(["py", "-3", "-m", "pip", "--version"])
    )

    return {
        "os": platform.system(),
        "os_version": platform.version(),
        "arch": platform.machine(),
        "hardware": hardware_facts(req),
        "ram_mb": ram_mb(),
        "disk_mb": disk_mb(),
        "python": python_ver,
        "node": node,
        "pip": pip_ver,
        "npm": npm,
        "git": git_ver,
        "docker": cmd_version(["docker", "--version"]),
        "versions": toolchain_versions(req),
        "tools": tools,
        "env_vars_present": present,
        "env_vars_missing": missing,
        "services_running": running,
        "services_missing": svc_missing,
    }


def _refresh_host_path() -> None:
    """Reload machine+user PATH so tools installed outside this shell are visible."""
    if not WINDOWS:
        return
    try:
        import winreg

        parts: list[str] = []
        for root, sub in (
            (winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"),
            (winreg.HKEY_CURRENT_USER, "Environment"),
        ):
            try:
                with winreg.OpenKey(root, sub) as key:
                    val, _ = winreg.QueryValueEx(key, "Path")
                    if val:
                        parts.append(str(val))
            except OSError:
                pass
        if not parts:
            return
        merged = os.pathsep.join(parts)
        # Keep current process dirs first, then registry PATH.
        current = os.environ.get("PATH") or ""
        os.environ["PATH"] = os.pathsep.join(
            [p for p in (current.split(os.pathsep) + merged.split(os.pathsep)) if p]
        )
    except Exception:
        pass


def _git_fallback_path() -> str | None:
    if not WINDOWS:
        return None
    candidates = [
        r"C:\Program Files\Git\cmd\git.exe",
        r"C:\Program Files (x86)\Git\cmd\git.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Programs\Git\cmd\git.exe"),
    ]
    for path in candidates:
        if path and Path(path).is_file():
            return path
    return None


def run_install(repo: Path, req: dict, timeout: int, *, persistent: bool = False) -> dict:
    # mkdtemp + git clone: empty dir causes clone to fail. Handle both layouts.
    if not persistent:
        repo = _repo_root(repo)
    runtime = (req.get("runtime") or req.get("language") or "").lower()
    command = req.get("install_command")
    logs = []
    env = os.environ.copy()
    env["PIP_DISABLE_PIP_VERSION_CHECK"] = "1"
    env["NPM_CONFIG_FUND"] = "false"
    env["NPM_CONFIG_AUDIT"] = "false"

    try:
        if runtime in {"python", "py"} or (not persistent and (
                (repo / "requirements.txt").exists() or (repo / "pyproject.toml").exists())):
            venv = repo / (".venv" if persistent else ".setup-check")
            if persistent:
                for var in ("PYTHONHOME", "PYTHONPATH", "PIP_TARGET", "PIP_PREFIX", "PIP_USER", "PIP_ROOT"):
                    env.pop(var, None)
                env["PIP_CONFIG_FILE"] = os.devnull
                env["PIP_REQUIRE_VIRTUALENV"] = "1"
            logs.append(f"$ {sys.executable} -m venv {venv}")
            r = subprocess.run(
                [sys.executable, "-I", "-m", "venv", str(venv)],
                env=env,
                capture_output=True,
                text=True,
                timeout=60,
                cwd=str(repo),
            )
            logs.append((r.stdout or "") + (r.stderr or ""))
            if r.returncode != 0:
                return _install_result(True, False, r.returncode, "\n".join(logs), "python -m venv")
            pip = _venv_bin(venv, "pip")
            py = _venv_bin(venv, "python")
            if (repo / "requirements.txt").exists():
                cmd = [str(pip), "install", "-r", "requirements.txt"]
            elif (repo / "pyproject.toml").exists():
                cmd = [str(pip), "install", "."]
            elif command and command.startswith("pip"):
                cmd = [str(py), "-m", *command.split()]
            else:
                cmd = [str(pip), "install", "."]
            return _run_install_cmd(cmd, repo, logs, timeout, env)

        if runtime in {"node", "javascript", "typescript"} or (repo / "package.json").exists():
            if persistent:
                for key in list(env):
                    if key.lower() in {"npm_config_global", "npm_config_prefix", "npm_config_location", "node_path"}:
                        env.pop(key)
                env["NPM_CONFIG_GLOBAL"] = "false"
            if (repo / "pnpm-lock.yaml").exists() and resolve_cmd("pnpm"):
                cmd = [resolve_cmd("pnpm") or "pnpm", "install", "--ignore-scripts"]
                return _run_install_cmd(cmd, repo, logs, timeout, env)
            if (repo / "yarn.lock").exists() and resolve_cmd("yarn"):
                yarn = resolve_cmd("yarn") or "yarn"
                cmd = [yarn, "install", "--ignore-scripts"]
                if WINDOWS and yarn.lower().endswith((".cmd", ".bat")):
                    return _run_install_cmd(
                        subprocess.list2cmdline(cmd), repo, logs, timeout, env, shell=True
                    )
                return _run_install_cmd(cmd, repo, logs, timeout, env)
            npm = resolve_cmd("npm")
            if not npm:
                return _install_result(True, False, 127, "npm is not on PATH", "npm install")
            cmd = [npm, "install", "--ignore-scripts", "--no-audit", "--no-fund"]
            if persistent:
                cmd.extend(["--global=false", "--prefix", "."])
            if WINDOWS and npm.lower().endswith((".cmd", ".bat")):
                return _run_install_cmd(
                    subprocess.list2cmdline(cmd),
                    repo,
                    logs,
                    timeout,
                    env,
                    shell=True,
                )
            return _run_install_cmd(cmd, repo, logs, timeout, env)

        if command:
            # last resort: run inferred command but still inside the sandbox cwd
            cmd = command if WINDOWS else ["bash", "-lc", command]
            if isinstance(cmd, str):
                return _run_install_cmd(cmd, repo, logs, timeout, env, shell=True)
            return _run_install_cmd(cmd, repo, logs, timeout, env)

        return _install_result(
            True,
            False,
            None,
            "No install command could be inferred (no requirements.txt / pyproject.toml / package.json)",
            None,
        )
    except subprocess.TimeoutExpired:
        return _install_result(True, False, None, "\n".join(logs) + "\n[timed out]", command)
    except Exception as exc:
        return _install_result(True, False, 1, f"{chr(10).join(logs)}\n{exc}", command)


def run_boot(repo: Path, req: dict, wait: int, *, persistent: bool = False) -> dict:
    if not persistent:
        repo = _repo_root(repo)
    command = req.get("start_command")
    port = req.get("health_port")
    path = req.get("health_path") or "/"
    if not command:
        if (repo / "manage.py").exists():
            command = "python manage.py runserver 0.0.0.0:8000"
            port = port or 8000
        elif (repo / "package.json").exists():
            command = "npm start"
            port = port or 3000
        elif (repo / "app.py").exists():
            command = f"{sys.executable} app.py"
            port = port or 5000
        elif (repo / "main.py").exists():
            command = f"{sys.executable} main.py"
            port = port or 8000
        else:
            return {
                "attempted": True,
                "ok": False,
                "port": port,
                "health": "No start command inferred",
                "logs": "",
                "command": None,
            }

    env = os.environ.copy()
    env.setdefault("PYTHONUNBUFFERED", "1")
    env.setdefault("PORT", str(port or 8000))
    # Prefer the sandbox venv interpreter for Python apps
    venv_py = _venv_bin(repo / (".venv" if persistent else ".setup-check"), "python")
    if persistent and venv_py.exists():
        env["VIRTUAL_ENV"] = str(repo / ".venv")
        env["PATH"] = str(venv_py.parent) + os.pathsep + env.get("PATH", "")
        if command.startswith(sys.executable + " "):
            command = "python " + command[len(sys.executable) + 1:]
    launch = command
    if venv_py.exists() and command.startswith("python "):
        launch = f'"{venv_py}" {command[len("python "):]}'
    elif venv_py.exists() and command.startswith("uvicorn "):
        launch = f'"{venv_py}" -m {command}'

    logs = [f"$ {launch}"]
    popen_kwargs: dict = {
        "cwd": str(repo),
        "stdout": subprocess.PIPE,
        "stderr": subprocess.STDOUT,
        "env": env,
        "text": True,
    }
    if WINDOWS:
        popen_kwargs["shell"] = True
        popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        popen_kwargs["shell"] = True
        popen_kwargs["start_new_session"] = True

    proc = subprocess.Popen(launch, **popen_kwargs)
    output: list[str] = []
    reader = threading.Thread(target=_drain_stdout, args=(proc, output), daemon=True)
    reader.start()
    deadline = time.time() + max(wait, 4)
    ok = False
    health_msg = None
    try:
        while time.time() < deadline:
            if proc.poll() is not None:
                health_msg = "process exited before becoming healthy"
                break
            if port and port_open(int(port)):
                probed = http_probe(int(port), path)
                if probed and "setup-readiness" in probed:
                    health_msg = "port is in use by the readiness API, not the target app"
                    ok = False
                    break
                if probed is not None:
                    ok = True
                    health_msg = probed
                    break
                ok = True
                health_msg = f"port {port} is listening"
                break
            time.sleep(0.4)
        else:
            health_msg = health_msg or f"timed out waiting for port {port or '(unknown)'}"
    finally:
        _stop(proc)
        reader.join(timeout=1.5)

    return {
        "attempted": True,
        "ok": ok,
        "port": port,
        "health": health_msg,
        "logs": _cap("\n".join(logs + output)),
        "command": command,
    }


def _run_install_cmd(cmd, repo: Path, logs: list[str], timeout: int, env: dict, shell: bool = False) -> dict:
    display = cmd if isinstance(cmd, str) else " ".join(cmd)
    logs.append(f"$ {display}")
    proc = subprocess.run(
        cmd,
        cwd=str(repo),
        capture_output=True,
        text=True,
        timeout=timeout,
        env=env,
        shell=shell,
    )
    logs.append((proc.stdout or "") + (proc.stderr or ""))
    return _install_result(True, proc.returncode == 0, proc.returncode, "\n".join(logs), display)


def _install_result(attempted, ok, code, logs, command) -> dict:
    return {
        "attempted": attempted,
        "ok": ok,
        "exit_code": code,
        "logs": _cap(logs or ""),
        "diagnosis": None,
        "command": command,
    }


def _repo_root(path: Path) -> Path:
    if (path / ".git").exists() or (path / "package.json").exists() or (path / "requirements.txt").exists():
        return path
    children = [p for p in path.iterdir() if p.is_dir()]
    if len(children) == 1:
        return children[0]
    return path


def _venv_bin(venv: Path, name: str) -> Path:
    if WINDOWS:
        exe = f"{name}.exe" if not name.endswith(".exe") else name
        return venv / "Scripts" / exe
    return venv / "bin" / name


def _safe_destination(path: Path) -> None:
    if (not path.is_absolute() or path == Path(path.anchor) or ".." in path.parts
            or str(path).startswith(("\\\\", "//"))):
        raise ValueError("Choose an absolute local project path, not a drive root or network share.")
    for part in (*reversed(path.parents), path):
        if part.is_symlink() or (WINDOWS and part.exists() and part.lstat().st_file_attributes & 0x400):
            raise ValueError("Choose a real directory, without linked folders or junctions.")
        if part.exists() and not part.is_dir():
            raise ValueError(f"Not a directory: {part}")


def target_destination(session: dict) -> tuple[Path, bool]:
    """An existing nonempty checkout is reusable only by the session that created it."""
    url = session.get("repo_url") or ""
    match = re.fullmatch(r"https://github\.com/[A-Za-z0-9_.-]+/([A-Za-z0-9_.-]+)", url)
    if not match or match[1] in (".", "..") or match[1].endswith("."):
        raise ValueError("Expected a public GitHub repository URL.")
    root = Path(session["target_path"])
    _safe_destination(root)
    if any(part.lower() in {".git", ".venv", "node_modules"} for part in root.parts) or (
            (root / "pyvenv.cfg").is_file() or (root / "conda-meta").is_dir()):
        raise ValueError("Select the project folder outside the environment or Git metadata directory.")
    child = root / match[1]
    previous = (session.get("install") or {}).get("destination")
    if previous:
        dest = Path(previous)
        if dest not in (root, child):
            raise ValueError("The saved checkout is outside the selected folder.")
        _safe_destination(dest)
        if dest.exists():
            _safe_destination(dest / ".git")
            receipt = dest / ".git" / "scout-session"
            if (receipt.is_symlink() or not receipt.is_file() or
                    receipt.read_text(encoding="utf-8") != session["session_id"] + "\n" + url):
                raise ValueError("Could not verify this checkout. Choose a new empty destination.")
            return dest, True
    dest = child if root.is_dir() and any(root.iterdir()) else root
    _safe_destination(dest)
    if dest.exists() and any(dest.iterdir()):
        raise ValueError(f"{dest} already contains files. Choose an empty folder or use Local folder.")
    return dest, False


def install_target(session: dict, timeout: int, approved_path: str | None = None) -> dict:
    """Persist approved project dependencies. Never remove or reset a selected directory."""
    checkout = None
    try:
        dest, reuse = target_destination(session)
        if approved_path and approved_path != str(dest):
            raise ValueError("Destination changed since the scan. Check the folder and rescan.")
        if not reuse:
            dest.mkdir(parents=True, exist_ok=True)
            logs, ok = git_clone(session["repo_url"], str(dest))
            if not ok:
                return _install_result(True, False, 1, logs, "git clone")
            marker = dest / ".git" / "scout-session"
            with marker.open("x", encoding="utf-8") as f:
                f.write(session["session_id"] + "\n" + session["repo_url"])
        checkout = str(dest)
        steps = []
        for folder in (dest, dest / "backend", dest / "frontend"):
            if not folder.exists():
                continue
            _safe_destination(folder)
            for name in ("requirements.txt", "pyproject.toml", "package.json", ".venv", "node_modules"):
                entry = folder / name
                if entry.is_symlink() or (WINDOWS and entry.exists() and entry.lstat().st_file_attributes & 0x400):
                    raise ValueError(f"Refusing linked installation path: {entry}")
            if not reuse and any((folder / name).exists() for name in (".venv", "node_modules")):
                raise ValueError("Clone contains a prebuilt dependency folder. Inspect it manually before installing.")
            if (folder / "requirements.txt").is_file() or (folder / "pyproject.toml").is_file():
                steps.append((folder, "python"))
            if (folder / "package.json").is_file():
                steps.append((folder, "node"))
        if not steps:
            raise ValueError("Clone saved. No supported manifest in the root, backend or frontend folder.")
        output = []
        for folder, runtime in steps:
            result = run_install(folder, {"runtime": runtime}, timeout, persistent=True)
            output.append(f"{folder} ({runtime})\n" + result["logs"])
            if not result["ok"]:
                break
        result["logs"] = _cap("\n".join(output))
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        result = _install_result(True, False, 1, str(exc), "Install in target folder")
    result["destination"] = checkout or (session.get("install") or {}).get("destination")
    return result


def git_clone(repo_url: str, dest: str) -> tuple[str, bool]:
    """Git accepts an empty directory and refuses to overwrite a nonempty one."""
    parent = str(Path(dest))
    if Path(dest).exists() and any(Path(dest).iterdir()):
        return "Destination is no longer empty. No files changed.", False
    proc = subprocess.run(
        ["git", "clone", "--depth", "1", repo_url, parent],
        capture_output=True,
        text=True,
        timeout=120,
    )
    logs = (proc.stdout or "") + (proc.stderr or "")
    return logs, proc.returncode == 0 and Path(parent).exists()


def resolve_cmd(name: str) -> str | None:
    """Resolve an executable on PATH, including Windows .cmd/.bat shims (npm, yarn, etc.)."""
    if not name:
        return None
    if os.path.isabs(name) and Path(name).exists():
        return name
    found = shutil.which(name)
    if found:
        return found
    if WINDOWS:
        for ext in (".cmd", ".bat", ".exe", ".COM"):
            found = shutil.which(name if name.lower().endswith(ext) else name + ext)
            if found:
                return found
        if name.lower() == "git":
            return _git_fallback_path()
    return None


def cmd_version(cmd: list[str]) -> str | None:
    if not cmd:
        return None
    resolved = list(cmd)
    if resolved[0] != sys.executable and not os.path.isabs(resolved[0]):
        path = resolve_cmd(resolved[0])
        if not path:
            return None
        resolved[0] = path
    try:
        # Windows .cmd/.bat requires shell=True unless we invoke via cmd.exe
        use_shell = WINDOWS and resolved[0].lower().endswith((".cmd", ".bat"))
        if use_shell:
            proc = subprocess.run(
                subprocess.list2cmdline(resolved),
                capture_output=True,
                text=True,
                timeout=8,
                shell=True,
            )
        else:
            proc = subprocess.run(resolved, capture_output=True, text=True, timeout=8)
    except Exception:
        return None
    text = ((proc.stdout or "") + (proc.stderr or "")).strip()
    if proc.returncode not in (0, None) and not text:
        return None
    if not text:
        return None
    line = text.splitlines()[0].strip()
    return line[:80]


def ram_mb() -> int | None:
    try:
        import psutil  # type: ignore

        return int(psutil.virtual_memory().total / (1024 * 1024))
    except Exception:
        pass
    if WINDOWS:
        try:
            import ctypes

            class MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("sullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]

            stat = MEMORYSTATUSEX()
            stat.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
                return int(stat.ullTotalPhys / (1024 * 1024))
        except Exception:
            return None
        return None
    try:
        pages = os.sysconf("SC_PAGE_SIZE")
        n = os.sysconf("SC_PHYS_PAGES")
        return int(pages * n / (1024 * 1024))
    except Exception:
        return None


def disk_mb(folder=None) -> int | None:
    try:
        target = os.environ.get("SystemDrive", "C:\\") if WINDOWS else "/"
        usage = shutil.disk_usage(folder or target)
        return int(usage.free / (1024 * 1024))
    except Exception:
        return None


def port_open(port: int, host: str = "127.0.0.1") -> bool:
    try:
        with socket.create_connection((host, int(port)), timeout=0.35):
            return True
    except Exception:
        return False


def http_probe(port: int, path: str) -> str | None:
    url = f"http://127.0.0.1:{int(port)}{path if path.startswith('/') else '/' + path}"
    try:
        req = urllib.request.Request(url, method="GET", headers={"User-Agent": "setup-check-agent"})
        with urllib.request.urlopen(req, timeout=2.5) as resp:
            body = resp.read(400).decode("utf-8", errors="replace")
            return f"HTTP {resp.status} {url} {body[:120]!r}"
    except urllib.error.HTTPError as exc:
        return f"HTTP {exc.code} {url}"
    except Exception:
        return None


def _drain_stdout(proc: subprocess.Popen, bucket: list[str]) -> None:
    if not proc.stdout:
        return
    try:
        for line in iter(proc.stdout.readline, ""):
            if not line:
                break
            bucket.append(line)
    except Exception:
        return


def _stop(proc: subprocess.Popen) -> None:
    if proc.poll() is not None:
        return
    try:
        proc.terminate()
        try:
            proc.wait(timeout=3)
            return
        except subprocess.TimeoutExpired:
            pass
        if WINDOWS:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                capture_output=True,
                timeout=5,
            )
        else:
            proc.kill()
    except Exception:
        pass


def api_get(url: str) -> dict:
    req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "setup-check-agent"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def api_post(url: str, payload: dict) -> dict:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        method="POST",
        headers={
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": "setup-check-agent",
        },
    )
    with urllib.request.urlopen(req, timeout=120) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _cap(text: str) -> str:
    if len(text) <= LOG_CAP:
        return text
    return text[:1000] + "\n...\n" + text[-(LOG_CAP - 1200) :]


def _tail(text: str, n: int) -> str:
    lines = [ln for ln in text.splitlines() if ln.strip()]
    return "\n".join("    " + ln for ln in lines[-n:])


def _print_fingerprint(fp: dict) -> None:
    print(f"    OS       {fp.get('os')} {fp.get('arch')}")
    print(f"    Python   {fp.get('python') or 'not found'}")
    print(f"    Node     {fp.get('node') or 'not found'}")
    print(f"    RAM      {fp.get('ram_mb') or '?'} MB   free disk {fp.get('disk_mb') or '?'} MB")
    print(f"    tools    {', '.join(fp.get('tools') or []) or 'none'}")


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print("\nAborted.", file=sys.stderr)
        raise SystemExit(130)
