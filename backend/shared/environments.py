"""Compare folder metadata independently of the running agent's global interpreter."""
from dataclasses import replace
from collections import defaultdict
import re

from . import doctor, toolchains


def _status(eco, version, specs):
    if not version:
        return "unknown"
    if not specs:
        return "detected"
    try:
        if eco == "python":
            specs = [("==" + s + (".*" if s.count(".") == 1 else ""))
                     if re.fullmatch(r"\d+(?:\.\d+){1,2}", s) else s for s in specs]
        if eco == "npm" and not re.fullmatch(r"\d+\.\d+\.\d+(?:[-+].+)?", version):
            return "unknown"
        if eco in ("python", "npm"):
            result = doctor.matches(eco, version, specs)
        else:
            result = toolchains.satisfies(version, specs[0])
        return "match" if result else "mismatch" if result is False else "unknown"
    except (ValueError, TypeError, AttributeError):
        return "unknown"


def _compare_project(project, item, fp, constraint):
    eco = item["ecosystem"]
    version = item.get("version")
    packages = item.get("packages") or {}
    # Never apply the global interpreter's Python version to a different virtualenv.
    if eco == "python":
        fp = replace(fp, python=version)
    grouped = defaultdict(list)
    uncertain = set()
    for edge in project["edges"]:
        active = doctor.active(edge, fp)
        if active is False:
            continue
        if active is None:
            uncertain.add(edge["name"])
        grouped[edge["name"]].append(edge["spec"])
    checks = []
    for name, specs in sorted(grouped.items()):
        have = packages.get(name)
        if not isinstance(have, str):
            have = None
        state = _status(eco, have, specs)
        if name in uncertain:
            state = "unknown"
        elif name not in packages and item.get("complete") and name in project.get("inspected", grouped):
            state = "missing"
        checks.append(dict(name=name, need=" and ".join(filter(None, specs)) or "any",
                           have=have, status=state))
    checks.sort(key=lambda c: c["status"] == "match")
    runtime = _status(eco, version, [constraint] if constraint else [])
    if (eco == "python" and re.fullmatch(r"\d+\.\d+", version or "")
            and re.search(r"\d+\.\d+\.\d+", constraint or "")):
        runtime = "unknown"
    return dict(root=project["root"], need=constraint or None,
                runtime=runtime,
                pin_status=_status(eco, item.get("pin"), [constraint] if constraint else []),
                checks=checks, matched=sum(c["status"] == "match" for c in checks))


def compare(session, payload):
    if not payload:
        return dict(items=[], notes=["Reconnect with the latest laptop agent to compare environments."])
    req = session.requirements
    plan = session.doctor_plan or {}
    projects = plan.get("projects", [])
    constraints = {t["key"]: t["constraint"] for t in req.toolchains} if req else {}
    if req:
        constraints[req.runtime] = req.runtime_constraint or req.runtime_version
    inspected = {eco:set(names) for eco,names in session.environment_packages().items()}
    results = []
    items = payload.get("items")
    if not isinstance(items, list):
        return dict(items=[], notes=["Invalid environment data. Update the laptop agent and retry."])
    for item in items[:40]:
        if not isinstance(item, dict) or not isinstance(item.get("packages", {}), dict):
            continue
        eco = item.get("ecosystem")
        if not isinstance(eco, str) or any(item.get(k) is not None and not isinstance(item[k], str)
                                           for k in ("location", "kind", "version", "pin")):
            continue
        key = "node" if eco == "npm" else eco
        candidates = [p for p in projects if p["ecosystem"] == eco]
        if not candidates and key in constraints:
            candidates = [dict(root=".", edges=[])]
        comparisons = []
        for project in candidates:
            want = project.get("runtime") or (constraints.get(key) if len(candidates) == 1 else None)
            comparisons.append(_compare_project({**project, "inspected":inspected.get(eco, set())},
                                                item, session.fingerprint, want))
        flags = {key: bool(item.get(key)) for key in ("active", "inherits", "uses_path")}
        scope = item.get("scope") if item.get("scope") in ("managed", "global", "working") else "folder"
        env_id = item.get("env_id")
        if not isinstance(env_id, str) or not re.fullmatch("[a-f0-9]{32}", env_id):
            env_id = None
        results.append({**flags, "scope":scope, "env_id":env_id,
                        **{k:item.get(k) for k in ("location", "ecosystem", "kind", "version", "pin")},
                        "comparisons":comparisons})
    groups = defaultdict(list)
    for item in results:
        for row in item["comparisons"]:
            groups[item["ecosystem"], row["root"]].append((item, row))
    for (eco, root), options in groups.items():
        if eco not in ("python", "npm"):
            continue
        ranked = []
        for item, row in options:
            # npm global packages are not a project's dependency tree.
            if (item["kind"] == "User Python" or (eco == "npm" and (
                    item["scope"] == "global" or item["kind"] != "Node modules"))):
                continue
            if row["runtime"] in ("mismatch", "unknown") or row["pin_status"] == "mismatch":
                continue
            total = len(row["checks"])
            if not total and row["runtime"] != "match":
                continue
            coverage = row["matched"] / total if total else 1
            unknown = sum(c["status"] == "unknown" for c in row["checks"])
            isolated = item["scope"] != "global" and not item["inherits"]
            rank = (coverage, -unknown, isolated, item["scope"] == "folder", item["active"])
            ranked.append((rank, item, row))
        if not ranked:
            continue
        best = max(r[0] for r in ranked)
        for rank, item, row in ranked:
            if rank != best:
                continue
            row["best"] = True
            row["tied"] = sum(r[0] == best for r in ranked) > 1
            missing = len(row["checks"]) - row["matched"]
            if item["scope"] == "global":
                reason = "Use this Python version to create an isolated venv before installing."
            elif missing:
                reason = f"Closest runtime fit. Review {missing} package(s) before use."
            elif not row["checks"]:
                reason = "Runtime matches. No direct package requirements were verified."
            else:
                reason = "All checked direct dependencies match."
            row["reason"] = reason
    notes = payload.get("notes")
    report = dict(items=results, notes=[s for s in notes if isinstance(s, str)] if isinstance(notes, list) else [])
    report["inventory"] = bool(payload.get("inventory"))
    if session.target_path:
        for field in ("destination", "destination_error"):
            if isinstance(payload.get(field), str):
                report[field] = payload[field]
    return report
