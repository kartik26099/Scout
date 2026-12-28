"""Measured readiness for one combination of project environments."""
import json
import re
from collections import defaultdict

from .environments import _status
from .models import Requirements
from .toolchains import compare

WEIGHTS = {"Runtime":20, "Tools":10, "Availability":20, "Versions":15,
           "Conflicts":10, "Configuration":10, "Installation":5, "Startup":10}


def requirements(files):
    """Use explicit project constraints only. Do not guess minimums from package names."""
    def data(name):
        try:
            value = json.loads(files.get(name, "{}"))
            return value if isinstance(value, dict) else {}
        except (ValueError, TypeError):
            return {}

    pkg, spec = data("package.json"), data("scout.json")
    out = {}
    for name in ("os", "cpu"):
        values = spec.get(name, pkg.get(name))
        if isinstance(values, list):
            clean = [v.lower() for v in values[:20] if isinstance(v, str) and re.fullmatch(r"!?[\w-]+", v)]
            if clean:
                out[name] = clean
    for name in ("ram_mb", "disk_mb", "vram_mb"):
        if type(spec.get(name)) is int and 0 < spec[name] < 10**9:
            out[name] = spec[name]
    if spec.get("nvidia_gpu") is True:
        out["nvidia_gpu"] = True
    if re.fullmatch(r"\d{1,2}\.\d{1,2}", str(spec.get("cuda", ""))):
        out["cuda"] = str(spec["cuda"])
    libs = spec.get("libraries")
    if isinstance(libs, list):
        out["libraries"] = [x for x in libs[:12] if isinstance(x, str) and re.fullmatch(r"[A-Za-z]\w{0,39}", x)]
    return out


def configuration(req, fp, boot):
    checks = {}
    for name in req.env_vars:
        checks[name] = True if name in fp.env_vars_present else False if name in fp.env_vars_missing else None
    for name in req.services:
        if name != "docker":
            checks[name + " listener"] = True if name in fp.services_running else False if name in fp.services_missing else None
    hw = req.hardware
    facts = fp.hardware
    if req.health_port and not boot.ok:
        checks[f"Port {req.health_port} free"] = facts.get("port_free")
    for key, actual, label in [("ram_mb", fp.ram_mb, "RAM"), ("disk_mb", fp.disk_mb, "Free disk"),
                               ("vram_mb", facts.get("vram_mb"), "NVIDIA VRAM")]:
        if key in hw:
            checks[f"{label} ≥ {hw[key]} MB"] = actual >= hw[key] if type(actual) is int else None
    aliases = {"windows":"win32", "amd64":"x64", "x86_64":"x64", "aarch64":"arm64", "macos":"darwin"}
    for key, actual in (("os", fp.os), ("cpu", fp.arch)):
        if hw.get(key):
            have = aliases.get(actual.lower(), actual.lower()) if actual else "unknown"
            allow = [aliases.get(v, v) for v in hw[key] if not v.startswith("!")]
            deny = [aliases.get(v[1:], v[1:]) for v in hw[key] if v.startswith("!")]
            checks[f"{key.upper()} {have} vs {', '.join(hw[key])}"] = (
                None if have == "unknown" else have not in deny and (not allow or have in allow or "any" in allow))
    if hw.get("nvidia_gpu"):
        checks["NVIDIA GPU"] = facts.get("nvidia_gpu")
    if hw.get("cuda"):
        version = str(facts.get("cuda", ""))
        checks["CUDA toolkit ≥ " + hw["cuda"]] = (
            tuple(map(int, version.split("."))) >= tuple(map(int, hw["cuda"].split(".")))
            if re.fullmatch(r"\d+\.\d+", version) else None)
    for name in hw.get("libraries", []):
        checks["Library " + name] = facts.get("libraries", {}).get(name)
    return checks


def penalties(issues):
    unique = {}
    for issue in issues:
        key = (issue["ecosystem"], issue["root"], issue["package"])
        title = issue["title"].lower()
        cost = (0.5 if issue["severity"] != "conflict" else 3 if "peer" in title or
                any(" peer →" in line for line in issue["evidence"]) else 2 if "lock" in title else 4)
        unique[key] = max(unique.get(key, 0), cost)
    return unique


def selected(report):
    return {(item["ecosystem"], row["root"]):item["env_id"]
            for item in (report or {}).get("items", []) if item.get("env_id")
            for row in item["comparisons"] if row.get("selected")}


def versions(report):
    return {(i["ecosystem"], row["root"]):i.get("version")
            for i in (report or {}).get("items", []) for row in i["comparisons"] if row.get("selected")}


def calculate(session, choices=None, previous=None, *, refresh_doctor=False):
    score, fp = session.score, session.fingerprint
    if not score or not fp:
        return
    req = session.requirements or Requirements()
    report = session.environments or {}
    plan = (session.doctor_plan or {}).get("projects", [])
    projects = {(p["ecosystem"], p["root"]):p for p in plan if p["edges"] or p.get("runtime")}
    groups = defaultdict(list)
    for item in report.get("items", []):
        eco = item["ecosystem"]
        if eco not in ("npm", "python") or item["kind"] == "User Python":
            continue
        if eco == "npm" and (item["scope"] == "global" or item["kind"] != "Node modules"):
            continue
        for row in item["comparisons"]:
            groups[eco, row["root"]].append((item, row))
    choices = selected(report) if choices is None else choices
    prior_versions = versions(report)
    active = {}
    for key, options in groups.items():
        item, row = next((pair for pair in options if choices.get(key) and pair[0].get("env_id") == choices[key]),
                         next((pair for pair in options if pair[1].get("best")), options[0]))
        active[key] = row
        for _, candidate in options:
            candidate["selected"] = candidate is row
    if plan and (refresh_doctor or (prior_versions and prior_versions != versions(report))):
        from . import doctor
        findings = doctor.analyze(session.doctor_plan, fp, versions=versions(report))
        if (session.doctor or {}).get("online"):
            findings["notes"].append("Runtime changed. Recheck registries for the selected environment.")
        doctor.apply_report(session, findings)
    tools = {"git"} if session.source == "github" else set()
    if req.package_manager:
        tools.add(req.package_manager)
    if "docker" in req.services:
        tools.add("docker")
    for eco, _ in projects:
        managers = ("npm", "yarn", "pnpm", "bun") if eco == "npm" else ("pip", "poetry", "pipenv", "uv", "conda")
        if not tools.intersection(managers):
            tools.add(managers[0])
    tool_checks = {t:bool(t in fp.tools or getattr(fp, t, None) or fp.versions.get(t)) for t in sorted(tools)}
    config = configuration(req, fp, session.boot)
    issues = (session.doctor or {}).get("issues", [])
    costs = penalties(issues)
    chain = {r["key"]:{"ok":True, "warn":None, "gap":False}[r["status"]] for r in compare(req, fp)}
    base = {}
    if req.runtime in ("python", "node"):
        eco = "npm" if req.runtime == "node" else "python"
        if not any(k[0] == eco for k in projects.keys() | active.keys()):
            projects[eco, "."] = {}
    elif req.runtime and not chain:
        chain[req.runtime] = bool(req.runtime in fp.tools or getattr(fp, req.runtime, None))
    # A selected interpreter supersedes the same runtime on PATH, including secondary runtimes.
    for eco, runtime in (("python", "python"), ("npm", "node")):
        if any(k[0] == eco for k in active):
            chain.pop(runtime, None)
    for (eco, root), project in projects.items():
        runtime = "node" if eco == "npm" else "python"
        have = re.search(r"\d+\.\d+(?:\.\d+)?", getattr(fp, runtime, "") or "")
        need = project.get("runtime") or ((req.runtime_constraint or req.runtime_version) if runtime == req.runtime else None)
        state = _status(eco, have.group(), [need] if need else []) if have else "mismatch"
        base[eco, root] = dict(runtime=state, checks=[
            dict(status="unknown", name=n) for n in sorted({e["name"] for e in project.get("edges", [])})])

    # Count each matrix column once, even for large multi-root comparisons.
    totals = {}
    for row in list(base.values()) + [r for options in groups.values() for _, r in options]:
        packages = row["checks"]
        present = [c for c in packages if c["status"] in ("match", "mismatch") or c.get("have")]
        totals[id(row)] = (len(packages), len(present), sum(c["status"] == "missing" for c in packages),
                           sum(c["status"] == "match" for c in present),
                           sum(c["status"] == "mismatch" for c in present))

    def evaluate(selection, deductions=costs):
        parts = []
        def part(label, fraction, status, detail):
            weight = WEIGHTS[label] if fraction is not None else 0
            parts.append(dict(label=label, weight=weight, points=round((fraction or 0)*weight, 2),
                              status=status if weight else "N/A", detail=detail))

        def checks(label, values):
            bad = [k for k,v in values.items() if v is False]
            unknown = [k for k,v in values.items() if v is None]
            ok = sum(v is True for v in values.values())
            msg = [f"{ok}/{len(values)} verified"] if values else []
            if bad:
                msg.append("Failed · " + ", ".join(bad[:6]))
            if unknown:
                msg.append("Unchecked · " + ", ".join(unknown[:6]))
            if not unknown and not bad:
                msg.extend(list(values)[:6])
            part(label, ok / len(values) if values else None,
                 "Blocked" if bad else "Unverified" if unknown else "Verified", " · ".join(msg))

        runtimes = dict(chain)
        counts = [(0, 0, 0, 0, 0)]
        for (eco, root), row in {**base, **selection}.items():
            runtimes[f"{eco} · {root}"] = (False if row.get("pin_status") == "mismatch" else
                {"match":True, "detected":True, "unknown":None, "mismatch":False}[row["runtime"]])
            counts.append(totals[id(row)])
        checks("Runtime", runtimes or {"Runtime":None})
        checks("Tools", tool_checks)
        total, present, missing, matches, mismatches = map(sum, zip(*counts))
        unknown = total - present - missing
        part("Availability", present/total if total else None,
             "Blocked" if missing else "Unverified" if unknown else "Verified",
             f"{present}/{total} present · {missing} missing · {unknown} unverified")
        part("Versions", matches/present if present else None,
             "Blocked" if mismatches else "Verified" if matches == present else "Unverified",
             f"{matches}/{present} installed versions match · {mismatches} conflicts")
        loss = min(10, sum(deductions.values()))
        hard = sum(v >= 2 for v in deductions.values())
        part("Conflicts", 1-loss/10 if deductions or (session.doctor or {}).get("checked") else None,
             "Blocked" if hard else "Review" if deductions else "Verified",
             f"{hard} blocking · {len(deductions)-hard} to review · {loss:g} points deducted")
        checks("Configuration", config)
        for label, result, required in (("Installation", session.install, req.install_command or total),
                                         ("Startup", session.boot, req.start_command)):
            proof = result.attempted and result.ok is not None
            partial = label == "Installation" and total and matches == total and any(
                row.get("verified_install") for row in selection.values())
            value = int(result.ok) if proof else 0.5 if partial else 0 if required else None
            part(label, value, "Verified" if value == 1 else "Blocked" if proof else "Unverified",
                 "Project check passed" if value == 1 else "Project check failed" if proof else
                 "Direct packages verified after selective install. Full setup untested." if partial else "Not tested")
        maximum = sum(p["weight"] for p in parts)
        earned = sum(p["points"] for p in parts)
        percent = round(100 * earned / maximum) if maximum else 0
        status = next((s for s in ("Blocked", "Unverified", "Review") if any(p["status"] == s for p in parts)), "Verified")
        return min(percent, 100 if status == "Verified" else 99), status, parts

    current = versions(report)
    alternatives = {}
    for key, options in groups.items():
        for item, row in options:
            version = item.get("version")
            if key in projects and plan and current[key] != version:
                from . import doctor
                if (key, version) not in alternatives:
                    subset = dict(projects=[projects[key]], notes=[]) if "locked" in projects[key] else None
                    changes = doctor.analyze(subset, fp, versions={key:version})["issues"] if subset else []
                    alternatives[key, version] = penalties([i for i in issues if (i["ecosystem"], i["root"]) != key] + changes)
            row["readiness"] = evaluate({**active, key:row}, alternatives.get((key, version), costs))[0]
    percent, status, parts = evaluate(active)
    before = previous or (score.breakdown and {"percent":score.percent,"parts":score.breakdown})
    score.change = None
    if before and before.get("parts"):
        changed = [p["label"] for p,old in zip(parts, before["parts"]) if p != old]
        if changed:
            score.change = dict(delta=percent-before["percent"], categories=changed)
    score.percent, score.breakdown, score.status = percent, parts, status
    score.engine = "measured"
    score.summary = f"{status} · " + (" · ".join(p["label"] for p in parts if p["status"] == status)
                                    if status != "Verified" else "All applicable checks passed")
    score.blockers = [b for b in score.blockers if
                      not (b.id == "toolchain-python" and any(k[0] == "python" for k in active))
                      and not (b.id == "toolchain-node" and any(k[0] == "npm" for k in active))
                      and not (b.id == "git-missing" and "git" not in tools)
                      and not any(b.id in (f"{rt}-missing", f"{rt}-mismatch") and
                                  any(k[0] == eco for k in active)
                                  for rt,eco in (("node","npm"),("python","python")))]
