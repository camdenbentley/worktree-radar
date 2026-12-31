"""Compare branches and worktrees without changing the repository."""
from __future__ import annotations

import itertools
import os
import posixpath
import re
from dataclasses import replace
from typing import Dict, Iterable, List, Optional, Tuple

from .config import CODES, SEVERITIES, Config, load_config, matches
from .gitrepo import GitRepo, RadarError, content
from .model import (
    Branch, FileChange, Finding, Report, config_locations, dependency_delta,
    detect_base, short,
)
from . import semantic as sem


class Analyzer:
    def __init__(self, repo: GitRepo, config: Config):
        self.repo = repo
        self.config = config
        self._changes: Dict[Tuple[str, str], List[FileChange]] = {}
        self._merges: Dict[Tuple[str, str], Tuple[Optional[str], List[str], Optional[str]]] = {}
        self.findings: List[Finding] = []
        self.notes: List[str] = []

    def excluded(self, path: str) -> bool:
        return matches(path, self.config.exclude)

    def changes(self, old: str, new: str) -> List[FileChange]:
        key = (old, new)
        if key not in self._changes:
            raw = self.repo.changes(old, new)
            oids = []
            for c in raw:
                for side in ("old", "new"):
                    if c[side + "_mode"] not in ("160000", "000000", "120000"):
                        oids.append(c[side + "_oid"])
            self.repo.prefetch(oids)
            self._changes[key] = [
                FileChange(
                    status=c["status"], path=c["path"], old_path=c["old_path"],
                    old=content(self.repo, c, "old"), new=content(self.repo, c, "new"),
                    old_oid=c["old_oid"], new_oid=c["new_oid"],
                    old_mode=c["old_mode"], new_mode=c["new_mode"],
                )
                for c in raw
            ]
        return self._changes[key]

    def merge(self, a: str, b: str):
        key = (a, b)
        if key not in self._merges:
            try:
                tree, conflicts = self.repo.merge(a, b)
                self._merges[key] = (tree, conflicts, None)
            except RadarError as exc:
                self._merges[key] = (None, [], str(exc))
        return self._merges[key]

    def add(self, code: str, branches: List[str], paths: Iterable[str], message: str, suggestion: str = "") -> None:
        if code in self.config.disable:
            return
        f = Finding(code, self.config.severity.get(code, CODES[code][0]), branches,
                    list(dict.fromkeys(paths)), message, suggestion)
        if f not in self.findings:
            self.findings.append(f)

    def note(self, text: str) -> None:
        if text not in self.notes:
            self.notes.append(text)

    def discover(self, base_name: str, selected: List[str], all_branches: bool, mode: str) -> Tuple[Branch, List[Branch]]:
        repo = self.repo
        worktrees = repo.worktrees()
        entries: Dict[str, dict] = {}
        for wt in worktrees:
            if wt.get("bare"):
                continue
            path = str(wt.get("worktree", ""))
            branch = wt.get("branch")
            if branch:
                label = str(branch)
                if label.startswith("refs/heads/"):
                    label = label[len("refs/heads/"):]
            else:
                label = "detached:" + (os.path.basename(path.rstrip(os.sep)) or path)
            unique = label
            n = 2
            while unique in entries:
                unique = f"{label}-{n}"
                n += 1
            entries[unique] = wt

        normalized_base = base_name[len("refs/heads/"):] if base_name.startswith("refs/heads/") else base_name

        def worktree_for(label: str) -> Optional[dict]:
            wt = entries.get(label)
            return wt if wt is not None and wt.get("branch") else None

        base_wt = worktree_for(normalized_base)
        all_paths = [str(w["worktree"]) for w in worktrees if w.get("worktree")]

        def make(name: str, ref: str, wt: Optional[dict], required: bool) -> Optional[Branch]:
            head = None
            usable = False
            if wt is not None:
                path = str(wt["worktree"])
                if wt.get("prunable") or not os.path.isdir(path):
                    self.note(f"{name}: worktree is missing or prunable ({path}); using committed state")
                else:
                    usable = True
                h = wt.get("HEAD")
                if h and set(str(h)) != {"0"}:
                    head = str(h)
            if head is None:
                head = repo.resolve(ref)
            if head is None:
                if required:
                    raise RadarError(f"unknown branch, revision, or worktree: {name}")
                self.note(f"{name}: skipped because it has no commits")
                return None
            branch = Branch(name=name, head=head, commit=head, worktree=str(wt["worktree"]) if wt else None)
            if wt is not None and usable and mode != "committed":
                others = [p for p in all_paths if os.path.realpath(p) != os.path.realpath(branch.worktree or "")]
                try:
                    branch.commit, branch.dirty, notes = repo.snapshot(
                        str(branch.worktree), head, mode == "all", others
                    )
                except RadarError as exc:
                    raise RadarError(f"cannot snapshot worktree for {name}: {exc}") from exc
                for n in notes:
                    self.note(f"{name}: {n}")
            return branch

        base = make(normalized_base, base_name, base_wt, True)
        assert base is not None
        candidates: List[Tuple[str, str, Optional[dict], bool]] = []

        if not selected and not all_branches:
            for label, wt in entries.items():
                candidates.append((label, "refs/heads/" + label, wt, False))
        if all_branches:
            for label in repo.local_branches():
                candidates.append((label, "refs/heads/" + label, worktree_for(label), True))
            for label, wt in entries.items():
                if not wt.get("branch"):
                    candidates.append((label, label, wt, False))

        for arg in selected:
            if not arg.startswith("-") and repo.resolve("refs/heads/" + arg):
                candidates.append((arg, "refs/heads/" + arg, worktree_for(arg), True))
                continue
            if arg in entries:
                candidates.append((arg, arg, entries[arg], True))
                continue
            matched = None
            possible = os.path.realpath(os.path.abspath(arg))
            for label, wt in entries.items():
                if possible == os.path.realpath(str(wt.get("worktree", ""))):
                    matched = label
                    break
            if matched is not None:
                candidates.append((matched, matched, entries[matched], True))
            else:
                candidates.append((arg, arg, None, True))

        branches: List[Branch] = []
        seen = {base.name}
        for name, ref, wt, required in candidates:
            if name in seen:
                continue
            seen.add(name)
            b = make(name, ref, wt, required)
            if b is not None:
                branches.append(b)
        return base, branches

    def run(self, base_name: str, selected: Optional[List[str]] = None, all_branches: bool = False,
            mode: str = "all", order: str = "auto", focus: Optional[str] = None) -> Report:
        base, branches = self.discover(base_name, selected or [], all_branches, mode)
        repo = self.repo
        for b in branches:
            b.ahead, b.behind = repo.ahead_behind(base.head, b.head)
            mb = repo.merge_base(base.commit, b.commit)
            if mb:
                b.changes = self.changes(mb, b.commit)
            self.check_scope(b)

        pairs = [(base, b) for b in branches] + list(itertools.combinations(branches, 2))
        for a, b in pairs:
            self.compare(a, b)

        plan = self.make_plan(base, branches, order)
        findings = self.findings
        if focus is not None:
            names = [base.name] + [b.name for b in branches]
            if focus not in names:
                raise RadarError(f"--focus {focus!r} is not among the analyzed branches: {', '.join(names)}")
            findings = [f for f in findings if focus in f.branches]
        findings = sorted(findings, key=lambda f: -SEVERITIES[f.severity])
        if not branches:
            self.note("No other worktrees or branches were selected.")
        return Report(base, branches, findings, plan, self.notes, mode, focus)

    def check_scope(self, b: Branch) -> None:
        allowed = self.config.allowed(b.name)
        if allowed is None:
            return
        outside = []
        for c in b.changes:
            for p in c.paths():
                if not self.excluded(p) and not matches(p, allowed):
                    outside.append(p)
        if outside:
            self.add(
                "OUT_OF_SCOPE", [b.name], outside,
                f"{b.name} changed {len(outside)} path(s) outside its assigned lane.",
                "Move these changes to the responsible branch or update the lane in the configuration.",
            )

    def compare(self, a: Branch, b: Branch) -> None:
        names = [a.name, b.name]
        mb = self.repo.merge_base(a.commit, b.commit)
        if not mb:
            self.add("UNRELATED", names, [], f"{a.name} and {b.name} have no common ancestor.",
                     "Check that both branches belong to the same project history.")
            return
        ac = self.changes(mb, a.commit)
        bc = self.changes(mb, b.commit)
        if not ac or not bc:
            return

        _, conflicts, error = self.merge(a.commit, b.commit)
        if error:
            self.add("UNRELATED", names, [], f"Could not simulate merging {a.name} and {b.name}: {error}")
            return
        visible_conflicts = [p for p in conflicts if not self.excluded(p)]
        if visible_conflicts:
            self.add(
                "MERGE_CONFLICT", names, visible_conflicts,
                f"Git reports merge conflicts in {len(visible_conflicts)} file(s).",
                f"Integrate {a.name} and {b.name} locally, resolve the listed files, and rerun the tests.",
            )

        left = [c for c in ac if not all(self.excluded(p) for p in c.paths())]
        right = [c for c in bc if not all(self.excluded(p) for p in c.paths())]
        self.compare_files(a.name, b.name, left, right, set(conflicts))
        self.compare_dependencies(a.name, b.name, left, right)
        self.compare_migrations(a.name, b.name, left, right)
        self.compare_case(a.name, b.name, left, right)
        self.cross(a.name, b.name, left, right)
        self.cross(b.name, a.name, right, left)

    def compare_files(self, an: str, bn: str, left: List[FileChange], right: List[FileChange], conflicts: set) -> None:
        index: Dict[str, int] = {}
        for i, c in enumerate(right):
            for p in c.paths():
                index.setdefault(p, i)
        for x in left:
            idx = [index[p] for p in x.paths() if p in index]
            if not idx:
                continue
            y = right[idx[0]]
            ps = list(dict.fromkeys(x.paths() + y.paths()))
            if any(p in conflicts for p in ps):
                continue
            if sem.dependency_group(x.path) and sem.dependency_group(x.path) == sem.dependency_group(y.path):
                continue
            path = y.path if y.status == "R" else x.path
            if (x.status != "D" and y.status != "D" and x.path == y.path
                    and x.new_oid == y.new_oid and x.new_mode == y.new_mode):
                self.add("FILE_OVERLAP", [an, bn], [path], "Both branches made the same resulting change.",
                         "Check whether the two branches duplicated the same work.")
                continue
            common = []
            if x.old_oid == y.old_oid:
                for hx in x.hunks:
                    for hy in y.hunks:
                        if sem.overlaps(hx, hy):
                            common.append(sem.describe_hunk(hx))
            common = list(dict.fromkeys(common))
            detail = ""
            if common:
                detail = "; changes touch the same original locations (" + ", ".join(common[:3]) + ")"
            self.add(
                "FILE_OVERLAP", [an, bn], [path],
                f"Both branches changed this file; Git can merge the text{detail}.",
                "Review the combined file and run its tests after merging.",
            )

    def compare_dependencies(self, an: str, bn: str, left: List[FileChange], right: List[FileChange]) -> None:
        def groups(cs):
            g: Dict[Tuple[str, str], List[FileChange]] = {}
            for c in cs:
                key = sem.dependency_group(c.old_path if c.status == "D" else c.path)
                if key:
                    g.setdefault(key, []).append(c)
            return g

        ga, gb = groups(left), groups(right)
        for key in sorted(set(ga) & set(gb)):
            xs, ys = ga[key], gb[key]
            paths = list(dict.fromkeys(c.path for c in xs + ys))
            self.add(
                "DEPENDENCY_OVERLAP", [an, bn], paths,
                f"Both branches changed {key[1]} dependency files; a clean textual merge can leave an inconsistent lockfile.",
                "After merging, regenerate the lockfile with the package manager and run a clean install.",
            )
            by_path = {y.path: y for y in ys}
            for x in xs:
                y = by_path.get(x.path)
                if y is None or posixpath.basename(x.path) in sem.LOCKFILES:
                    continue
                dx, dy = dependency_delta(x), dependency_delta(y)
                for dep in sorted(set(dx) & set(dy)):
                    vx, vy = dx[dep], dy[dep]
                    if vx != vy:
                        sx = "removed" if vx is None else (repr(vx) if vx else "any version")
                        sy = "removed" if vy is None else (repr(vy) if vy else "any version")
                        scope, _, depname = dep.partition(":")
                        self.add(
                            "DEPENDENCY_VERSION", [an, bn], [x.path],
                            f"{depname} ({scope}): {an} set {sx}; {bn} set {sy}.",
                            "Choose one dependency requirement and verify compatibility with both changes.",
                        )

    def compare_migrations(self, an: str, bn: str, left: List[FileChange], right: List[FileChange]) -> None:
        def collect(cs):
            result: Dict[Tuple[str, str], set] = {}
            for c in cs:
                if c.status not in ("A", "R", "C"):
                    continue
                m = sem.migration(c.path, self.config.migration_dirs)
                if not m:
                    continue
                if c.status == "R":
                    old = sem.migration(c.old_path, self.config.migration_dirs)
                    if old and old.directory == m.directory and old.number == m.number:
                        continue
                result.setdefault((m.directory, m.number), set()).add(m.unit)
            return result

        ma, mb = collect(left), collect(right)
        for key in sorted(set(ma) & set(mb)):
            pairs = [(x, y) for x in sorted(ma[key]) for y in sorted(mb[key]) if x != y]
            if not pairs:
                continue
            paths = list(dict.fromkeys(p for pair in pairs for p in pair))
            last = paths[0].split("/")[len(key[0].split("/"))]
            digits = re.search(r"\d+", last)
            number = digits.group(0) if digits else key[1]
            self.add(
                "MIGRATION_COLLISION", [an, bn], paths,
                f"Both branches add migration number {number} in {key[0]}.",
                "Keep the first migration that lands and renumber or regenerate the other one.",
            )

    def compare_case(self, an: str, bn: str, left: List[FileChange], right: List[FileChange]) -> None:
        def collect(cs):
            result: Dict[str, Tuple[str, bool]] = {}
            for c in cs:
                if c.status in ("A", "R", "C", "M"):
                    created = c.status != "M"
                    key = c.path.casefold()
                    if key not in result or created:
                        result[key] = (c.path, created)
            return result

        ca, cb = collect(left), collect(right)
        for key in sorted(set(ca) & set(cb)):
            (pa, a_new), (pb, b_new) = ca[key], cb[key]
            if pa != pb and (a_new or b_new):
                self.add(
                    "CASE_COLLISION", [an, bn], [pa, pb],
                    "These paths differ only by letter case and may collide on macOS or Windows.",
                    "Rename one of the paths so that both are distinct on case-insensitive filesystems.",
                )

    def cross(self, an: str, bn: str, source: List[FileChange], target: List[FileChange]) -> None:
        """Find ways in which changes by source affect code changed by target."""
        source_definitions: Optional[Dict[str, str]] = None
        for x in source:
            removed_file = x.status == "D" or (x.status == "R" and x.old_path != x.path)
            if removed_file:
                for y in target:
                    if x.old_path in y.paths():
                        continue
                    for number, line in y.added_lines():
                        if sem.file_reference(line, x.old_path):
                            what = (f"{an} deleted {x.old_path}" if x.status == "D"
                                    else f"{an} renamed {x.old_path} to {x.path}")
                            self.add(
                                "REMOVED_FILE", [an, bn], [x.old_path, y.path],
                                f"{what}; {bn} references it at {y.path}:{number}: {short(line)}",
                                "Update the reference to the replacement file or restore the removed file.",
                            )
                            break

            data_path = x.path
            if (sem.ext(data_path) in sem.DATA_EXT and not sem.dependency_group(data_path)
                    and x.status != "D" and not sem.migration(data_path, self.config.migration_dirs)):
                for y in target:
                    if data_path in y.paths() or y.status == "D" or y.new is None:
                        continue
                    if sem.ext(y.path) not in sem.CODE_EXT:
                        continue
                    for number, line in enumerate(y.new.splitlines(), 1):
                        if sem.file_reference(line, data_path, imports=False):
                            self.add(
                                "CROSS_FILE", [an, bn], [data_path, y.path],
                                f"{an} changed {data_path}, which is referenced by {y.path}:{number}, a file changed by {bn}.",
                                "Run the tests for the combined data and code after integrating both branches.",
                            )
                            break

            if not sem.language(x.old_path) and not sem.language(x.path):
                continue
            old_defs = x.definitions("old")
            new_defs = x.definitions("new")
            if old_defs is None or new_defs is None:
                continue

            for name, before in sorted(old_defs.items()):
                if len(name) < 3 or (name.startswith("__") and name.endswith("__")):
                    continue
                after = new_defs.get(name)
                if after is not None:
                    sig_before = sorted((d.kind, d.signature) for d in before)
                    sig_after = sorted((d.kind, d.signature) for d in after)
                    if sig_before == sig_after:
                        continue
                moved_to = None
                if after is None:
                    if source_definitions is None:
                        source_definitions = {}
                        for c in source:
                            for n in (c.definitions("new") or {}):
                                source_definitions.setdefault(n, c.path)
                    moved_to = source_definitions.get(name)

                for y in target:
                    if y.path in x.paths() or y.status == "D" or y.new is None:
                        continue
                    if sem.ext(y.path) not in sem.CODE_EXT:
                        continue
                    uses = sem.identifiers(y.added_lines())
                    if name not in uses:
                        continue
                    if name in (y.definitions("new") or {}):
                        continue
                    number, line = uses[name]
                    if after is None:
                        what = f"{an} removed {before[0].kind} {name} from {x.old_path}"
                        if moved_to:
                            what += f" (it now appears in {moved_to})"
                    else:
                        old_sig = " | ".join(sem.readable_signature(d.signature) for d in before)
                        new_sig = " | ".join(sem.readable_signature(d.signature) for d in after)
                        what = f"{an} changed the signature of {name} in {x.path} from ({old_sig}) to ({new_sig})"
                    self.add(
                        "API_CHANGE", [an, bn], [x.path, y.path],
                        f"{what}; {bn} added a use at {y.path}:{number}: {short(line)}",
                        "Check the combined code and update the caller to match the new definition.",
                    )

    def make_plan(self, base: Branch, branches: List[Branch], order: str) -> List[dict]:
        current = base.commit
        integrated: List[str] = [base.name]
        steps: List[dict] = []
        weights: Dict[Tuple[str, str], int] = {}
        for f in self.findings:
            if len(f.branches) == 2:
                w = (1, 4, 12)[SEVERITIES[f.severity]]
                a, b = f.branches
                weights[(a, b)] = weights.get((a, b), 0) + w
                weights[(b, a)] = weights.get((b, a), 0) + w

        def risk(b: Branch) -> int:
            return sum(weights.get((b.name, other), 0) for other in integrated)

        remaining = []
        for b in branches:
            if (self.repo.is_ancestor(b.commit, base.commit)
                    or (not b.changes and self.repo.merge_base(base.commit, b.commit) is not None)):
                steps.append({"branch": b.name, "status": "nothing", "conflicts": [], "risk": 0})
            else:
                remaining.append(b)

        while remaining:
            chosen = None
            if order == "given":
                chosen = remaining[0]
            else:
                ranked = sorted(remaining, key=lambda b: (risk(b), len(b.changes), branches.index(b)))
                for b in ranked:
                    _, conflicts, error = self.merge(current, b.commit)
                    if error is None and not conflicts:
                        chosen = b
                        break
                if chosen is None:
                    for b in remaining:
                        self.defer(steps, b, self.merge(current, b.commit), integrated, risk(b))
                    break
            remaining.remove(chosen)
            attempt = self.merge(current, chosen.commit)
            tree, conflicts, error = attempt
            if error is not None or conflicts:
                self.defer(steps, chosen, attempt, integrated, risk(chosen))
                continue
            assert tree is not None
            current = self.repo.commit_tree(tree, [current, chosen.commit], "worktree-radar simulated merge")
            steps.append({"branch": chosen.name, "status": "clean", "conflicts": [], "risk": risk(chosen)})
            integrated.append(chosen.name)
        # Keep the report deterministic and put branches with nothing to do at the end.
        return [s for s in steps if s["status"] != "nothing"] + [s for s in steps if s["status"] == "nothing"]

    def defer(self, steps: List[dict], b: Branch, attempt, integrated: List[str], risk: int) -> None:
        _, conflicts, error = attempt
        step = {"branch": b.name, "status": "deferred", "conflicts": list(conflicts), "risk": risk}
        if error:
            step["error"] = error
        steps.append(step)
        for p in conflicts:
            if self.excluded(p):
                continue
            covered = any(
                f.code == "MERGE_CONFLICT" and b.name in f.branches
                and any(other in f.branches for other in integrated) and p in f.paths
                for f in self.findings
            )
            if not covered:
                self.add(
                    "SEQUENCE_CONFLICT", [b.name] + list(integrated), [p],
                    f"{b.name} conflicts with the combined result of {', '.join(integrated)}.",
                    "Integrate the earlier branches first, then rebase this branch and resolve the combined conflict.",
                )


def scan(
    path: str = ".",
    base: Optional[str] = None,
    branches: Optional[List[str]] = None,
    all_branches: bool = False,
    mode: str = "all",
    order: str = "auto",
    focus: Optional[str] = None,
    config_path: Optional[str] = None,
    config: Optional[Config] = None,
    exclude: Optional[List[str]] = None,
) -> Tuple[Report, Config]:
    """Analyze a repository and return the report and effective configuration."""
    if mode not in ("all", "tracked", "committed"):
        raise RadarError(f"unknown mode: {mode}")
    if order not in ("auto", "given"):
        raise RadarError(f"unknown order: {order}")
    with GitRepo(path) as repo:
        cfg = config if config is not None else load_config(config_path, config_locations(repo))
        if exclude:
            cfg = replace(cfg, exclude=list(cfg.exclude) + list(exclude))
        base_name = detect_base(repo, base or cfg.base)
        report = Analyzer(repo, cfg).run(base_name, branches, all_branches, mode, order, focus)
        return report, cfg
