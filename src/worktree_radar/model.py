"""Discover parallel work and compare it without changing the repository."""
from __future__ import annotations

import os

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

from .config import SEVERITIES
from .gitrepo import GitRepo, RadarError
from . import semantic as sem


@dataclass
class FileChange:
    status: str
    path: str
    old_path: str
    old: Optional[str]
    new: Optional[str]
    old_oid: str = ""
    new_oid: str = ""
    old_mode: str = ""
    new_mode: str = ""
    _hunks: Optional[List[sem.Hunk]] = field(default=None, repr=False)
    _defs: dict = field(default_factory=dict, repr=False)

    @property
    def hunks(self) -> List[sem.Hunk]:
        if self._hunks is None:
            self._hunks = sem.diff_lines(self.old, self.new) if self.old is not None and self.new is not None else []
        return self._hunks

    def definitions(self, side: str):
        if side not in self._defs:
            if side == "old":
                self._defs[side] = sem.definitions(self.old_path, self.old) if self.status != "A" else {}
            else:
                self._defs[side] = sem.definitions(self.path, self.new) if self.status != "D" else {}
        return self._defs[side]

    def added_lines(self) -> List[Tuple[int, str]]:
        if self.new is None:
            return []
        lines = self.new.splitlines()
        result = []
        for h in self.hunks:
            for j in range(h.j1, h.j2):
                if j < len(lines):
                    result.append((j + 1, lines[j]))
        return result

    def paths(self) -> List[str]:
        return list(dict.fromkeys([self.old_path, self.path]))

    def counts(self) -> Tuple[int, int]:
        return sum(h.j2 - h.j1 for h in self.hunks), sum(h.i2 - h.i1 for h in self.hunks)


@dataclass
class Branch:
    name: str
    head: str
    commit: str
    worktree: Optional[str] = None
    dirty: bool = False
    ahead: int = 0
    behind: int = 0
    changes: List[FileChange] = field(default_factory=list)

    def to_dict(self) -> dict:
        files = []
        added = removed = 0
        for c in self.changes:
            a, r = c.counts()
            added += a
            removed += r
            item = {"path": c.path, "status": c.status, "added": a, "removed": r}
            if c.old_path != c.path:
                item["old_path"] = c.old_path
            files.append(item)
        return {
            "name": self.name,
            "head": self.head,
            "worktree": self.worktree,
            "dirty": self.dirty,
            "ahead": self.ahead,
            "behind": self.behind,
            "added": added,
            "removed": removed,
            "files": files,
        }


@dataclass
class Finding:
    code: str
    severity: str
    branches: List[str]
    paths: List[str]
    message: str
    suggestion: str = ""

    def to_dict(self) -> dict:
        return {
            "code": self.code,
            "severity": self.severity,
            "branches": self.branches,
            "paths": self.paths,
            "message": self.message,
            "suggestion": self.suggestion,
        }


@dataclass
class Report:
    base: Branch
    branches: List[Branch]
    findings: List[Finding]
    plan: List[dict]
    notes: List[str]
    mode: str
    focus: Optional[str] = None

    def summary(self) -> Dict[str, int]:
        result = {"error": 0, "warning": 0, "info": 0}
        for f in self.findings:
            result[f.severity] += 1
        return result

    def failed(self, fail_on: str) -> bool:
        if fail_on == "never":
            return False
        threshold = SEVERITIES[fail_on]
        return any(SEVERITIES[f.severity] >= threshold for f in self.findings)

    def to_dict(self) -> dict:
        return {
            "schema_version": 1,
            "mode": self.mode,
            "base": self.base.to_dict(),
            "branches": [b.to_dict() for b in self.branches],
            "findings": [f.to_dict() for f in self.findings],
            "plan": self.plan,
            "notes": self.notes,
            "focus": self.focus,
            "summary": self.summary(),
        }


def detect_base(repo: GitRepo, requested: Optional[str]) -> str:
    if requested:
        if not repo.resolve(requested):
            raise RadarError(f"base revision does not exist: {requested}")
        return requested
    for name in ("main", "master"):
        if repo.resolve("refs/heads/" + name):
            return name
    p = repo.run("symbolic-ref", "--quiet", "refs/remotes/origin/HEAD", ok=(0, 1, 128))
    if p.returncode == 0:
        value = p.stdout.decode().strip()
        if value.startswith("refs/remotes/"):
            name = value[len("refs/remotes/"):]
            if repo.resolve(name):
                return name
    raise RadarError("cannot determine the base branch; pass --base REF")


def config_locations(repo: GitRepo) -> List[str]:
    locations = [repo.root]
    for wt in repo.worktrees()[:1]:
        p = wt.get("worktree")
        if p and not wt.get("bare") and os.path.realpath(p) != os.path.realpath(repo.root):
            locations.append(p)
    return locations


def dependency_delta(c: FileChange) -> dict:
    old = sem.dependencies(c.old_path, c.old) if c.status != "A" else {}
    new = sem.dependencies(c.path, c.new) if c.status != "D" else {}
    delta = {}
    for key in set(old) | set(new):
        if key not in new:
            delta[key] = None
        elif key not in old or old[key] != new[key]:
            delta[key] = new[key]
    return delta


def short(line: str, limit: int = 120) -> str:
    line = line.strip()
    return line if len(line) <= limit else line[: limit - 3] + "..."
