"""Configuration loading and path matching."""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Dict, List, Optional

from .gitrepo import RadarError

CONFIG_NAME = ".worktree-radar.json"
SEVERITIES = {"info": 0, "warning": 1, "error": 2}

CODES = {
    "MERGE_CONFLICT": ("error", "Git cannot merge the two changes cleanly."),
    "SEQUENCE_CONFLICT": ("error", "A branch conflicts during sequential integration."),
    "MIGRATION_COLLISION": ("error", "Two branches add different migrations with the same number."),
    "CASE_COLLISION": ("warning", "New paths differ only by letter case."),
    "FILE_OVERLAP": ("info", "Both branches changed the same file, but Git merged it cleanly."),
    "DEPENDENCY_OVERLAP": ("warning", "Both branches changed related dependency files."),
    "DEPENDENCY_VERSION": ("warning", "Both branches made different changes to the same dependency."),
    "REMOVED_FILE": ("warning", "One branch removed or renamed a file that another branch references."),
    "API_CHANGE": ("warning", "One branch removed or changed a definition that another branch newly uses."),
    "CROSS_FILE": ("info", "One branch changed a data file referenced by code changed on another branch."),
    "OUT_OF_SCOPE": ("error", "A branch changed a file outside its assigned paths."),
    "UNRELATED": ("error", "Two branches have no common ancestor or could not be merged."),
}


@lru_cache(maxsize=1024)
def glob_regex(pattern: str) -> "re.Pattern[str]":
    p = pattern
    if p.startswith("./"):
        p = p[2:]
    anchored = "/" in p.rstrip("/") or p.startswith("/")
    p = p.lstrip("/")
    if p.endswith("/"):
        p += "**"
    out = []
    i = 0
    while i < len(p):
        c = p[i]
        if p.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif p.startswith("/**", i) and i + 3 == len(p):
            out.append("(?:/.*)?")
            i += 3
        elif p.startswith("**", i):
            out.append(".*")
            i += 2
        elif c == "*":
            out.append("[^/]*")
            i += 1
        elif c == "?":
            out.append("[^/]")
            i += 1
        elif c == "[" and "]" in p[i + 2:]:
            j = p.index("]", i + 2)
            body = p[i + 1:j]
            if body.startswith("!"):
                body = "^" + body[1:]
            out.append("[" + body.replace("\\", "\\\\") + "]")
            i = j + 1
        else:
            out.append(re.escape(c))
            i += 1
    prefix = "" if anchored else "(?:.*/)?"
    return re.compile("^" + prefix + "".join(out) + "$", re.DOTALL)


def matches(path: str, patterns: List[str]) -> bool:
    for p in patterns:
        try:
            if glob_regex(p).match(path):
                return True
        except re.error as exc:
            raise RadarError(f"invalid glob pattern {p!r}: {exc}") from exc
    return False


@dataclass
class Config:
    base: Optional[str] = None
    exclude: List[str] = field(default_factory=list)
    lanes: Dict[str, List[str]] = field(default_factory=dict)
    shared: List[str] = field(default_factory=list)
    disable: List[str] = field(default_factory=list)
    severity: Dict[str, str] = field(default_factory=dict)
    migration_dirs: List[str] = field(default_factory=list)
    fail_on: str = "error"
    source: Optional[str] = None

    def allowed(self, branch: str) -> Optional[List[str]]:
        if branch in self.lanes:
            return list(self.lanes[branch]) + list(self.shared)
        found = False
        result: List[str] = []
        for pattern, paths in self.lanes.items():
            # Branch patterns: '*' also crosses '/', unlike file patterns.
            rx = "".join(".*" if c == "*" else "." if c == "?" else re.escape(c) for c in pattern)
            if re.fullmatch(rx, branch):
                found = True
                result.extend(paths)
        return result + list(self.shared) if found else None


def _strings(value, name: str) -> List[str]:
    if not isinstance(value, list) or not all(isinstance(x, str) and x for x in value):
        raise RadarError(f"config '{name}' must be a list of non-empty strings")
    return list(value)


def load_config(path: Optional[str], search: List[str]) -> Config:
    chosen = None
    if path:
        chosen = Path(path)
        if not chosen.is_file():
            raise RadarError(f"config file does not exist: {path}")
    else:
        for directory in search:
            candidate = Path(directory) / CONFIG_NAME
            if candidate.is_file():
                chosen = candidate
                break
    if chosen is None:
        return Config()
    try:
        data = json.loads(chosen.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise RadarError(f"cannot read config {chosen}: {exc}") from exc
    if not isinstance(data, dict):
        raise RadarError("config must be a JSON object")
    known = {"base", "exclude", "lanes", "shared", "disable", "severity", "migration_dirs", "fail_on"}
    unknown = sorted(set(data) - known)
    if unknown:
        raise RadarError("unknown config key(s): " + ", ".join(unknown))
    c = Config(source=os.path.abspath(str(chosen)))
    if "base" in data:
        if not isinstance(data["base"], str) or not data["base"]:
            raise RadarError("config 'base' must be a non-empty string")
        c.base = data["base"]
    for name in ("exclude", "shared", "disable", "migration_dirs"):
        if name in data:
            setattr(c, name, _strings(data[name], name))
    if "lanes" in data:
        if not isinstance(data["lanes"], dict):
            raise RadarError("config 'lanes' must be an object mapping branch patterns to path lists")
        for branch, paths in data["lanes"].items():
            if not branch:
                raise RadarError("config 'lanes' contains an empty branch pattern")
            c.lanes[branch] = _strings(paths, f"lanes.{branch}")
    for code in c.disable:
        if code not in CODES:
            raise RadarError(f"unknown finding code in 'disable': {code}")
    if "severity" in data:
        sev = data["severity"]
        if not isinstance(sev, dict):
            raise RadarError("config 'severity' must be an object")
        for code, level in sev.items():
            if code not in CODES:
                raise RadarError(f"unknown finding code in 'severity': {code}")
            if not isinstance(level, str) or level not in SEVERITIES:
                raise RadarError(f"invalid severity for {code}: {level!r}")
        c.severity = dict(sev)
    if "fail_on" in data:
        if data["fail_on"] not in ("info", "warning", "error", "never"):
            raise RadarError("config 'fail_on' must be info, warning, error, or never")
        c.fail_on = data["fail_on"]
    return c
