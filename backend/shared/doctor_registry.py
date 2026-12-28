"""Bounded, read-only lookups. No manifest-provided URLs, downloads or commands."""
from functools import lru_cache
import json
import re
import time
from urllib.parse import quote
from urllib.request import HTTPRedirectHandler, Request, build_opener

from packaging.version import Version

from .doctor import NPM_NAME, matches, mapping


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


@lru_cache(maxsize=64)
def fetch(eco, name, version, bucket):
    # bucket expires results every 15 minutes. Keep only dependency metadata.
    if eco == "python":
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,213}", name):
            raise ValueError
        suffix = "/" + quote(version, safe="") if version else ""
        url = f"https://pypi.org/pypi/{name}{suffix}/json"
        accept = "application/json"
    else:
        if not NPM_NAME.fullmatch(name):
            raise ValueError
        url = "https://registry.npmjs.org/" + quote(name, safe="@")
        accept = "application/vnd.npm.install-v1+json"
    req = Request(url, headers={"Accept":accept, "User-Agent":"Scout-Dependency-Doctor/1.0"})
    limit = 6_000_000
    with build_opener(NoRedirect).open(req, timeout=3) as response:
        raw = response.read(limit + 1)
    if len(raw) > limit:
        raise ValueError
    body = json.loads(raw)
    if eco == "npm":
        return {v:dict(version=v, peers=mapping(item.get("peerDependencies")),
                       engines=mapping(item.get("engines")).get("node"),
                       optional=[n for n,flags in mapping(item.get("peerDependenciesMeta")).items()
                                 if mapping(flags).get("optional")])
                for v,item in mapping(body.get("versions")).items()
                if re.fullmatch(r"\d+\.\d+\.\d+", v) and not item.get("deprecated")}
    if version:
        info = body["info"]
        return dict(version=version, requires=info.get("requires_dist") or [],
                    engines=info.get("requires_python"))
    return {v:None for v,artifacts in body["releases"].items()
            if re.fullmatch(r"\d+(?:\.\d+){0,3}", v)
            and any(not a.get("yanked") for a in artifacts)}


class Registry:
    def __init__(self):
        self.notes = set()
        self.remaining = 24
        self.deadline = time.monotonic() + 12
        self.cache = {}

    def get(self, eco, name, version=""):
        key = eco, name, version
        if key in self.cache:
            return self.cache[key]
        if not self.remaining or time.monotonic() > self.deadline:
            self.notes.add("Registry lookup limit reached. Only part of the graph was checked.")
            return {}
        self.remaining -= 1
        try:
            result = fetch(*key, int(time.time() // 900))
        except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
            self.notes.add(f"Metadata unavailable for {name}.")
            result = {}
        self.cache[key] = result
        return result

    def release(self, eco, name, specs):
        versions = self.get(eco, name)
        for version in sorted(versions, key=Version, reverse=True):
            if matches(eco, version, specs):
                return versions[version] if eco == "npm" else self.get(eco, name, version)
        if versions:
            self.notes.add(f"No matching stable release verified for {name}.")
        return None

    def candidate(self, eco, name, specs, installed):
        meta = self.release(eco, name, specs)
        if not meta:
            return None
        try:
            if meta.get("engines") and installed and not matches(eco, installed, [meta["engines"]]):
                return None
        except (ValueError, TypeError, AttributeError):
            return None
        return meta["version"]
