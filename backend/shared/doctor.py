"""Dependency Doctor: static project graphs and optional public metadata checks."""
from __future__ import annotations

import json
import re
import tomllib
from collections import defaultdict
from pathlib import PurePosixPath

import nodesemver
from packaging.markers import Marker
from packaging.requirements import Requirement
from packaging.specifiers import SpecifierSet
from packaging.utils import canonicalize_name

from .models import Blocker
from .toolchains import SKIP

NPM_NAME = re.compile(r"(?:@[a-z0-9][a-z0-9._-]*/)?[a-z0-9][a-z0-9._-]{0,213}")
LIMIT = 500


def mapping(value):
    return value if isinstance(value, dict) else {}


def python_edge(line, source):
    req = Requirement(line)
    if req.url:
        raise ValueError("Non-registry dependency")
    return dict(name=canonicalize_name(req.name), spec=str(req.specifier), source=source,
                marker=str(req.marker or ""), extras=sorted(req.extras))


def npm_edge(name, spec, source):
    if not (isinstance(name, str) and len(name) <= 214 and NPM_NAME.fullmatch(name)
            and isinstance(spec, str) and len(spec) <= 120
            and re.fullmatch(r"[0-9vVxX*<>=^~|. \t-]*", spec)):
        raise ValueError("Unsupported npm dependency")
    if re.search(r"\d-\d", spec):
        raise ValueError("Prerelease range")
    nodesemver.Range(spec or "*", False)
    return dict(name=name, spec=spec or "*", source=source)


def graph(files):
    """Separate package roots and ecosystems so unrelated apps never collide."""
    projects = {}
    notes = set()
    for path, raw in sorted(files.items()):
        p = PurePosixPath(path.replace("\\", "/"))
        if SKIP.intersection(p.parts) or p.name not in {
            "requirements.txt", "pyproject.toml", "package.json", "package-lock.json"
        }:
            continue
        eco = "npm" if p.name.endswith(".json") else "python"
        root = str(p.parent)
        project = projects.setdefault((root, eco), dict(root=root, ecosystem=eco, edges=[], locked={}))
        edges = project["edges"]
        try:
            if eco == "python":
                if p.name == "pyproject.toml":
                    data = tomllib.loads(raw)
                    lines = data.get("project", {}).get("dependencies", [])
                    constraint = data.get("project", {}).get("requires-python")
                    if isinstance(constraint, str):
                        project["runtime"] = constraint
                    if not isinstance(lines, list):
                        raise ValueError
                    if "poetry" in data.get("tool", {}):
                        notes.add(f"{path} · Poetry-specific groups were skipped.")
                else:
                    lines = raw.splitlines()
                for number, line in enumerate(lines, 1):
                    if len(edges) >= LIMIT:
                        notes.add(f"{root} · First {LIMIT} declarations only.")
                        break
                    line = re.split(r"\s+#", line.strip(), 1)[0]
                    if not line or line.startswith("#"):
                        continue
                    try:
                        if len(line) > 512:
                            raise ValueError
                        origin = f"{path}:{number}" if p.name == "requirements.txt" else f"{path} · project.dependencies"
                        edges.append(python_edge(line, origin))
                    except ValueError:
                        notes.add(f"{path} · Unsupported entries or includes were skipped.")
                continue
            data = json.loads(raw)
            if p.name == "package-lock.json":
                packages = mapping(data.get("packages"))
                if not packages:
                    notes.add(f"{path} · Requires npm lockfile v2 or v3.")
                for key, entry in packages.items():
                    if not key.startswith("node_modules/") or key.count("node_modules/") != 1:
                        continue
                    name = key[len("node_modules/"):]
                    version = mapping(entry).get("version")
                    if not isinstance(version, str) or not re.fullmatch(r"\d+\.\d+\.\d+", version):
                        continue
                    if len(project["locked"]) >= 2000:
                        notes.add(f"{path} · Lockfile inspection limited to 2,000 packages.")
                        break
                    project["locked"][name] = dict(version=version, peers=mapping(entry.get("peerDependencies")),
                        engines=mapping(entry.get("engines")).get("node"),
                        optional=[n for n,flags in mapping(entry.get("peerDependenciesMeta")).items() if mapping(flags).get("optional")])
            else:
                constraint = mapping(data.get("engines")).get("node")
                if isinstance(constraint, str):
                    project["runtime"] = constraint
                for section in ("dependencies", "devDependencies", "peerDependencies"):
                    for name, spec in mapping(data.get(section)).items():
                        if len(edges) >= LIMIT:
                            notes.add(f"{root} · First {LIMIT} declarations only.")
                            break
                        try:
                            edges.append(npm_edge(name, spec, f"{path} · {section}"))
                        except (ValueError, TypeError, AttributeError):
                            notes.add(f"{path} · Unsupported ranges and non-registry dependencies were skipped.")
        except (ValueError, TypeError, AttributeError, RecursionError):
            notes.add(f"{path} · Could not parse this file. Check its format and size.")
    for project in projects.values():
        # Keep only the root releases and their peer edges, never lockfile URLs.
        names = {e["name"] for e in project["edges"]}
        project["locked"] = {k:v for k,v in project["locked"].items() if k in names}
    return dict(projects=list(projects.values()), notes=sorted(notes))


def matches(eco, version, specs):
    if eco == "python":
        return all(SpecifierSet(s).contains(version) for s in specs)
    return all(nodesemver.satisfies(version, s) for s in specs)


def disjoint(eco, specs):
    if eco == "python":
        return SpecifierSet(",".join(filter(None, specs))).is_unsatisfiable()
    # For stable npm versions, a nonempty intersection contains either 0.0.0
    # or the first stable version admitted by one comparator's lower bound.
    ranges = [nodesemver.Range(s, False) for s in set(specs)]
    candidates = {"0.0.0"}
    for rng in ranges:
        for group in rng.set:
            for comp in group:
                if comp.operator in ("", ">", ">="):
                    v = comp.semver
                    candidates.add(f"{v.major}.{v.minor}.{v.patch + (comp.operator == '>')}")
    return not any(all(rng.test(v) for rng in ranges) for v in candidates)


def runtime(fp, eco):
    raw = fp.python if eco == "python" else fp.node
    m = re.search(r"\d+\.\d+(?:\.\d+)?", raw or "")
    return m.group() if m else None


def active(edge, fp, extras=()):
    if not edge.get("marker"):
        return True
    marker = edge["marker"]
    py = runtime(fp, "python")
    platform = {"windows":"win32", "linux":"linux", "darwin":"darwin"}.get(fp.os.lower())
    env = {"python_version":".".join(py.split(".")[:2]) if py else None,
           "python_full_version":py, "sys_platform":platform,
           "os_name":("nt" if platform == "win32" else "posix") if platform else None,
           "platform_system":fp.os if platform else None, "platform_machine":fp.arch if fp.arch != "unknown" else None}
    # Never silently evaluate platform markers against the deployment host.
    tokens = re.findall(r"\b[a-zA-Z_]\w*\b", re.sub(r'"[^"]*"', "", marker))
    if any(t not in {"and","or","in","not","extra"} and not env.get(t) for t in tokens):
        return None
    values = {k:v for k,v in env.items() if v}
    return any(Marker(marker).evaluate({**values, "extra":extra}) for extra in extras or [""])


def analyze(plan, fp, registry=None):
    notes = set(plan["notes"])
    issues, links = [], []
    checked = 0
    for project in plan["projects"]:
        eco, root = project["ecosystem"], project["root"]
        groups = defaultdict(list)
        def issue(name, title, evidence, fix, hard=True):
            issues.append(dict(package=name, root=root, ecosystem=eco, title=title,
                               evidence=evidence, fix=fix, severity="conflict" if hard else "review"))

        for edge in project["edges"]:
            applies = active(edge, fp)
            if applies is None:
                notes.add("Some Python conditions need additional laptop information.")
            if applies:
                groups[edge["name"]].append(edge)
        direct = set(groups)
        declared = {name:[e["spec"] for e in entries] for name,entries in groups.items()}
        queue = list(groups)
        seen = set()
        while queue:
            name = queue.pop(0)
            if name in seen:
                continue
            seen.add(name)
            edges = groups[name]
            specs = [e["spec"] for e in edges]
            locked = project["locked"].get(name)
            if locked and not matches(eco, locked["version"], declared[name]):
                issue(name, "Lockfile mismatch", [f"package-lock.json → {name} {locked['version']}",
                      *[f"{e['source']} → {name} {e['spec']}" for e in edges]],
                      "Align package.json first. Refresh package-lock.json with npm install --package-lock-only --ignore-scripts, then review the diff.")
                continue
            meta = locked
            if not meta and registry and (eco == "python" or name in direct) and not disjoint(eco, specs):
                meta = registry.release(eco, name, specs)
            if not meta:
                continue
            version = meta["version"]
            parent = f"{name} {version}"
            tentative = any(e.get("tentative") for e in edges) or not (locked or any(
                s in (version, "==" + version, "=" + version) for s in specs))
            engine = meta.get("engines")
            installed = runtime(fp, eco)
            if engine and installed:
                try:
                    if not matches(eco, installed, [engine]):
                        tool = "Python" if eco == "python" else "Node.js"
                        issue(name, f"{tool} version mismatch", [f"{parent} requires {tool} {engine}", f"Laptop has {installed}"],
                              f"Choose a {tool} version satisfying {engine}, or check another release of {name}.",
                              eco == "python" and not tentative)
                except (TypeError, ValueError, AttributeError):
                    notes.add("Some runtime constraints could not be verified.")
            children = []
            if eco == "npm":
                for peer, spec in meta.get("peers", {}).items():
                    if peer not in direct and peer in meta.get("optional", []):
                        continue
                    try:
                        children.append(npm_edge(peer, spec, parent + " peer"))
                    except (ValueError, TypeError, AttributeError):
                        notes.add("Some npm peer constraints could not be verified.")
            else:
                extras = {x for e in edges for x in e.get("extras", [])}
                for requirement in meta.get("requires", []):
                    try:
                        child = python_edge(requirement, parent)
                        use = active(child, fp, extras)
                        if use is None:
                            notes.add("Some conditional dependencies could not be verified.")
                        if use:
                            children.append(child)
                    except (ValueError, TypeError):
                        notes.add("Some transitive Python requirements could not be parsed.")
            for child in children:
                if len(links) >= 500:
                    notes.add("Dependency graph limited to 500 relationships.")
                    break
                child["tentative"] = tentative
                target = child["name"]
                groups[target].append(child)
                links.append(dict(parent=parent, child=target, spec=child["spec"], root=root, ecosystem=eco))
                if target not in seen:
                    queue.append(target)
        checked += len(groups)
        for name, edges in groups.items():
            specs = [e["spec"] for e in edges]
            if not disjoint(eco, specs):
                lock = project["locked"].get(name)
                if (lock and matches(eco, lock["version"], declared[name])
                        and not matches(eco, lock["version"], specs)):
                    issue(name, "Locked version violates a peer requirement",
                          [f"package-lock.json → {name} {lock['version']}",
                           *[f"{e['source']} → {name} {e['spec']}" for e in edges]],
                          "Choose a version in the shared range and refresh package-lock.json.",
                          not any(e.get("tentative") for e in edges))
                continue
            hard = disjoint(eco, [e["spec"] for e in edges if not e.get("tentative")])
            evidence = [f"{e['source']} → {name} {e['spec'] or '*'}" for e in edges]
            fix = f"Change one of the parent package versions so their requirements for {name} overlap."
            if len(edges) == 1:
                fix = f"Correct the contradictory bounds in {edges[0]['source']} so at least one version is allowed."
            for i, edge in enumerate(edges):
                if edge not in project["edges"] or not edge["spec"]:
                    continue
                others = specs[:i] + specs[i+1:]
                if not others or disjoint(eco, others):
                    continue
                target = " and ".join(s for s in others if s) or "a supported range"
                fix = f"Edit {edge['source']}. Replace {name} {edge['spec']} with a version satisfying {target}."
                if registry:
                    candidate = registry.candidate(eco, name, others, installed=runtime(fp, eco))
                    if candidate:
                        pin = f"{name}=={candidate}" if eco == "python" else f'"{name}": "{candidate}"'
                        fix = f"Try {pin} in {edge['source']}. This published version satisfies the other listed constraints. Retest before committing."
                break
            issue(name, "Incompatible requirements" if hard else "Selected releases disagree", evidence, fix, hard)

    if registry:
        notes.update(registry.notes)
    return dict(checked=checked, issues=issues, links=links, notes=sorted(notes), online=bool(registry))


def apply_report(session, report):
    # Restore the original score before applying a repeat registry lookup.
    score = session.score
    if score and session.doctor_plan is not None:
        original = session.doctor_plan.setdefault("baseline", {"percent": score.percent, "summary": score.summary})
        score.percent, score.summary = original["percent"], original["summary"]
        score.blockers = [b for b in score.blockers if b.id != "dependency-conflict"]
    session.doctor = report
    preview = session.crash_preview
    if preview and session.doctor_plan is not None:
        original = session.doctor_plan.setdefault("preview_summary", preview["summary"])
        preview["summary"] = original
        preview["frames"] = [f for f in preview["frames"] if f.get("category") != "dependency-conflict"]
        _renumber(preview)
    count = sum(i["severity"] == "conflict" for i in report["issues"])
    if not count or not session.score:
        return
    if preview:
        frames = preview["frames"]
        position = next((i for i,f in enumerate(frames)
                         if f.get("category") not in ("runtime", "tooling")), len(frames))
        first = next(i for i in report["issues"] if i["severity"] == "conflict")
        frames.insert(position, dict(status="fail", category="dependency-conflict",
                                     title=f"Dependency conflict in {first['package']}",
                                     detail=first["title"], fix=first["fix"]))
        _renumber(preview)
        preview["summary"] = "Resolve the dependency conflicts before installing or starting the app."
    score.percent = min(score.percent, 72)
    score.summary = f"{score.percent}% ready — Dependency Doctor found {count} blocking conflict(s)."
    score.blockers.insert(0, Blocker("dependency-conflict", "Resolve dependency conflicts", "critical",
                                    f"{count} conflicting requirements or locked versions.",
                                    "Review the constraints and suggested changes in Dependency Doctor."))

def _renumber(preview):
    preview["predicted_fail_at"] = None
    for number, frame in enumerate(preview["frames"], 1):
        frame["step"] = number
        if frame["status"] == "fail" and preview["predicted_fail_at"] is None:
            preview["predicted_fail_at"] = number
