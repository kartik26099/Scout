"""Static language evidence. Never evaluate a repository's build scripts."""
import json
import re
from pathlib import PurePosixPath

from .models import Requirements, Fingerprint

LABELS = {
    "java": "Java JDK", "go": "Go", "rustc": "Rust", "c": "C", "cpp": "C++",
    "dotnet": "C# / .NET SDK", "php": "PHP", "ruby": "Ruby", "kotlin": "Kotlin",
    "flutter": "Flutter", "dart": "Dart", "swift": "Swift", "r": "R",
    "python": "Python", "node": "Node.js", "tsc": "TypeScript",
}
EXTENSIONS = {
    ".java": "java", ".go": "go", ".rs": "rustc", ".c": "c", ".cc": "cpp",
    ".cpp": "cpp", ".cxx": "cpp", ".hpp": "cpp", ".cs": "dotnet", ".php": "php",
    ".rb": "ruby", ".kt": "kotlin", ".kts": "kotlin", ".dart": "dart",
    ".swift": "swift", ".r": "r", ".ts": "tsc", ".tsx": "tsc",
    ".mts": "tsc", ".cts": "tsc",
}
MANIFESTS = {
    "pom.xml": "java", "build.gradle": "java", "build.gradle.kts": "java",
    ".java-version": "java", "go.mod": "go", "Cargo.toml": "rustc",
    "rust-toolchain.toml": "rustc", "global.json": "dotnet", "composer.json": "php",
    "Gemfile": "ruby", ".ruby-version": "ruby", "pubspec.yaml": "dart",
    "Package.swift": "swift", ".swift-version": "swift", "renv.lock": "r",
    "DESCRIPTION": "r", "tsconfig.json": "tsc", "CMakeLists.txt": None,
}
SKIP = {"vendor", "node_modules", ".git", "dist", "build", "target", ".venv",
        "venv", "fixtures", "examples", "docs", "third_party", "__pycache__"}


def manifest_path(path):
    p = PurePosixPath(path)
    return not SKIP.intersection(p.parts) and (
        p.name in MANIFESTS or p.suffix.lower() == ".csproj"
        or p.name in {"package.json", "requirements.txt", "pyproject.toml"}
    )


def match(pattern, text):
    m = re.search(pattern, text, re.I | re.M)
    return m.group(1).strip() if m else ""


def obj(text):
    try:
        data = json.loads(text)
        return data if isinstance(data, dict) else {}
    except (ValueError, RecursionError):
        return {}


def field(data, section, key):
    part = data.get(section)
    value = part.get(key) if isinstance(part, dict) else None
    return value if isinstance(value, str) else ""


def detect(req: Requirements, files, paths):
    found = {}

    def add(key, version="", source="", optional=False):
        if key not in found or (version and not found[key]["constraint"]):
            found[key] = dict(key=key, label=LABELS[key], constraint=version[:80],
                              source=source, optional=optional)

    names = sorted(set(paths) | set(files), key=lambda x: (x.count("/"), x))
    flutter_root = bool(re.search(r"^\s*flutter:", files.get("pubspec.yaml", ""), re.M))
    for path in names:
        p = PurePosixPath(path)
        if SKIP.intersection(p.parts) or (flutter_root and
                p.parts and p.parts[0] in {"ios", "android", "windows", "linux", "macos"}):
            continue
        name, raw = p.name, files.get(path, "")
        key = MANIFESTS.get(name)
        if name in {"Pipfile", ".python-version", "environment.yaml", "environment.yml", "setup.py"}:
            add("python", source=path)
        if name in {".nvmrc", ".node-version"}:
            add("node", source=path)
        if name == "DESCRIPTION" and not re.search(r"^(Package|Depends):", raw, re.M):
            continue
        if key:
            add(key, source=path, optional=key == "tsc")
        if name in (".java-version", ".ruby-version", ".swift-version"):
            version = match(r"^v?([\d.]+)", raw)
            if key == "java":
                version = re.sub(r"^1\.", "", version)
            add(key, version, path)
        elif name in ("pom.xml", "build.gradle", "build.gradle.kts"):
            java = match(r"(?:<(?:java.version|maven.compiler.release|maven.compiler.source|release|source)>|JavaLanguageVersion.of\(|jvmToolchain\(|sourceCompatibility\s*=?\s*['\"]?(?:JavaVersion.VERSION_)?)([\d._]+)", raw)
            if java:
                add("java", ">=" + re.sub(r"^1[._]", "", java), path)
            kv = match(r"""(?:<kotlin.version>|org\.jetbrains\.kotlin\.\w+['"]\s+version\s+['"]|kotlin\(["']jvm["']\)\s+version\s+['"])([\d.]+)""", raw)
            if kv:
                add("kotlin", kv, path, True)
        elif name == "go.mod":
            add("go", match(r"^go\s+([\d.]+)", raw), path)
        elif name in ("Cargo.toml", "rust-toolchain.toml"):
            add("rustc", match(r"""^\s*(?:rust-version|channel)\s*=\s*["']([\d.]+)""", raw), path)
        elif name == "global.json":
            sdk = field(obj(raw), "sdk", "version")
            if sdk:
                found.pop("dotnet", None)
                add("dotnet", "==" + sdk, path)
        elif p.suffix.lower() == ".csproj":
            target = match(r"<TargetFrameworks?>\s*net(?:coreapp)?(\d+\.\d+)", raw)
            add("dotnet", ">=" + target if target else "", path)
        elif name == "composer.json":
            add("php", field(obj(raw), "require", "php"), path)
        elif name == "Gemfile":
            add("ruby", match(r"""^\s*ruby\s+["']([^"']+)""", raw), path)
        elif name == "pubspec.yaml":
            env = match(r"^environment:[ \t]*(?:#[^\n]*)?\n((?:[ \t][^\n]*(?:\n|$))+)", raw)
            for tool in ("dart", "flutter"):
                v = match(r"""^\s*""" + ("sdk" if tool == "dart" else tool) + r""":\s*['"]?([^'"\n#]+)""", env)
                if v or (tool == "flutter" and re.search(r"^\s*flutter:", raw, re.M)):
                    add(tool, v, path)
        elif name == "Package.swift":
            add("swift", match(r"swift-tools-version:\s*([\d.]+)", raw), path)
        elif name == "DESCRIPTION":
            add("r", match(r"\bR\s*\(([^)]+)\)", raw), path)
        elif name == "renv.lock":
            add("r", field(obj(raw), "R", "Version"), path)
        elif name == "CMakeLists.txt":
            for tool, lang in (("cpp", "CXX"), ("c", "C")):
                std = match(r"\b(?:CMAKE_" + lang + r"_STANDARD\s+|" + lang + r"_std_)(\d+)", raw)
                if std:
                    add(tool, std, path)
        elif name == "package.json":
            data = obj(raw)
            ts = field(data, "devDependencies", "typescript") or field(data, "dependencies", "typescript")
            if ts:
                add("tsc", ts, path, True)
            add("node", field(data, "engines", "node"), path)
        elif name in ("requirements.txt", "pyproject.toml"):
            add("python", match(r"""requires-python\s*=\s*['"]([^'"]+)""", raw), path)

    for path in names:
        p = PurePosixPath(path)
        if SKIP.intersection(p.parts) or p.name in MANIFESTS or path.endswith(".d.ts"):
            continue
        key = EXTENSIONS.get(p.suffix.lower())
        if key and key not in found:
            # Generated platform launchers are not required for every Flutter target.
            if "flutter" in found and set(p.parts) & {"ios","android","windows","linux","macos"}:
                continue
            add(key, source=path, optional=key in ("tsc", "kotlin") and (
                key == "tsc" or any(n.endswith(("build.gradle", "build.gradle.kts")) for n in names)))
    for key, suffixes in (("python", (".py",)), ("node", (".js", ".jsx", ".mjs", ".cjs"))):
        if key not in found:
            source = next((n for n in names if n.endswith(suffixes)
                           and not SKIP.intersection(PurePosixPath(n).parts)), None)
            if source:
                add(key, source=source)
    if "tsc" in found and "node" not in found:
        add("node", source=found["tsc"]["source"])
    if not found:
        return req
    if req.runtime in ("python", "node") and req.runtime in found:
        first = req.runtime
    else:
        first = next((k for k in found if k != "tsc"), "node")
    if first == "dart" and "flutter" in found:
        first = "flutter"
    if first != req.runtime or first not in ("python", "node"):
        req.runtime = first
        req.runtime_constraint = found[first]["constraint"] or None
        req.runtime_version = match(r"(\d+(?:\.\d+)*)", req.runtime_constraint or "") or None
        req.start_command = req.install_command = req.package_manager = None
        req.packages = []
    if first not in ("python", "node"):
        req.language = LABELS[first]
        req.health_port = req.health_path = None
    elif first == "node":
        req.language = "typescript" if "tsc" in found else "javascript"
    else:
        req.language = "python"
    req.toolchains = [item for key, item in found.items()
                      if key != first or first not in ("python", "node")]
    return req


def _number(value):
    parts = value.split(".")
    return tuple(int(x) for x in parts) + (0,) * (3 - len(parts))


def satisfies(version, constraint):
    """Common numeric constraints only. Unknown syntax must stay unverified."""
    if not version:
        return None
    if not constraint or constraint == "*":
        return True
    if not re.fullmatch(r"\d{1,6}(?:\.\d{1,6}){0,2}", version):
        return None
    actual = _number(version)
    if "|" in constraint:
        options = [satisfies(version, part.strip()) for part in re.split(r"\|+", constraint)]
        return True if True in options else None if None in options else False
    rest = constraint.strip()
    passed = True
    while rest:
        m = re.match(r"(>=|<=|==|!=|>|<|=|\^|~>|~)?\s*v?(\d{1,6}(?:\.\d{1,6}){0,2})(?=$|[,\s])", rest)
        if not m:
            return None
        op, raw = m.groups()
        target = _number(raw)
        if op in ("^", "~", "~>"):
            index = next((i for i, n in enumerate(target) if n), 2) if op == "^" else (
                max(0, raw.count(".") - 1) if op == "~>" else min(1, raw.count(".")))
            upper = target[:index] + (target[index] + 1,) + (0,) * (2 - index)
            passed &= target <= actual < upper
        else:
            passed &= {"<": actual < target, "<=": actual <= target, ">": actual > target,
                       ">=": actual >= target, "=": actual == target, "==": actual == target,
                       "!=": actual != target, None: actual >= target}[op]
        rest = rest[m.end():].lstrip(" ,")
    return passed


def compare(req: Requirements | None, fp: Fingerprint):
    rows = []
    for item in req.toolchains if req else []:
        key, want = item["key"], item["constraint"]
        label = item["label"]
        versions = fp.versions if isinstance(fp.versions, dict) else {}
        have = versions.get(key)
        if not isinstance(have, str):
            have = None
        measured = key in versions
        if key in ("python", "node"):
            have = getattr(fp, key)
            measured = True
        need = f"{label} {want}".strip()
        if key in ("c", "cpp") and want:
            need = label + want
        fix = f"Install or select a compatible {label} toolchain and rescan."
        if not measured:
            status, have = "warn", "Not checked"
            fix = "Reconnect with the latest Scout agent and rescan."
        elif not have:
            status, have = "gap", "Not found on PATH"
        else:
            if key in ("c", "cpp") and want:
                result = {"yes": True, "no": False}.get(versions.get(key + "_standard"))
            else:
                version = match(r"(\d+(?:\.\d+){0,2})", str(have))
                if key == "java" and version.startswith("1."):
                    version = version[2:]
                result = satisfies(version, want)
            status = "ok" if result else "gap" if result is False else "warn"
            if result is None:
                fix = f"Verify {need} manually. Scout could not establish compatibility."
        pinned_sdk = key == "dotnet" and want.startswith("==") and versions.get(key)
        if status == "gap" and (item["optional"] or pinned_sdk):
            status = "warn"
            fix = f"Check the project-managed {label} version before installing a global tool."
        rows.append(dict(key=key, need=need, have=have, source=item["source"],
                         status=status, fix="" if status == "ok" else fix))
    return rows
