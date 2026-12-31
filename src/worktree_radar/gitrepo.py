"""Read-only Git access. All newly created Git objects live in a temporary directory."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

MAX_BLOB = 1_000_000


class RadarError(Exception):
    """An error that prevents the analysis from running."""


def decode(data: bytes) -> str:
    return data.decode("utf-8", errors="surrogateescape")


def encode(text: str) -> bytes:
    return text.encode("utf-8", errors="surrogateescape")


def split0(data: bytes) -> List[str]:
    return [decode(p) for p in data.split(b"\0") if p]


class GitRepo:
    def __init__(self, path: str = "."):
        self.path = os.path.abspath(path)
        self._tmp: Optional[tempfile.TemporaryDirectory] = None
        self._blobs: Dict[str, bytes] = {}
        self._counter = 0
        self.env = dict(os.environ)
        # The selected directory, not an inherited hook environment, determines the repo.
        for key in (
            "GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR",
            "GIT_PREFIX", "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES",
        ):
            self.env.pop(key, None)
        self.env.update({
            "GIT_OPTIONAL_LOCKS": "0",
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_NO_LAZY_FETCH": "1",
            "LC_ALL": "C",
            "GIT_AUTHOR_NAME": "worktree-radar",
            "GIT_AUTHOR_EMAIL": "worktree-radar@localhost",
            "GIT_COMMITTER_NAME": "worktree-radar",
            "GIT_COMMITTER_EMAIL": "worktree-radar@localhost",
            "GIT_AUTHOR_DATE": "2000-01-01T00:00:00+0000",
            "GIT_COMMITTER_DATE": "2000-01-01T00:00:00+0000",
        })

    def __enter__(self) -> "GitRepo":
        try:
            self._open()
        except BaseException:
            self.close()
            raise
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def close(self) -> None:
        if self._tmp is not None:
            self._tmp.cleanup()
            self._tmp = None

    def _open(self) -> None:
        if not os.path.isdir(self.path):
            raise RadarError(f"directory does not exist: {self.path}")
        version = self.text("version")
        m = re.search(r"(\d+)\.(\d+)", version)
        if not m or (int(m.group(1)), int(m.group(2))) < (2, 40):
            raise RadarError(f"Git 2.40 or newer is required (found {version})")
        self.root = self.text("rev-parse", "--show-toplevel")
        self.path = self.root
        objects = self.text("rev-parse", "--path-format=absolute", "--git-path", "objects")
        external = os.environ.get("GIT_OBJECT_DIRECTORY")
        if external:
            objects = os.path.abspath(external)
        self._tmp = tempfile.TemporaryDirectory(prefix="worktree-radar-")
        self.tmp = Path(self._tmp.name)
        objdir = self.tmp / "objects"
        objdir.mkdir()
        self.env["GIT_OBJECT_DIRECTORY"] = str(objdir)
        alt_dir = objdir / "info"
        alt_dir.mkdir()
        # Git automatically follows the original store's own info/alternates.
        (alt_dir / "alternates").write_bytes(encode(objects + "\n"))
        extra = os.environ.get("GIT_ALTERNATE_OBJECT_DIRECTORIES")
        if extra:
            self.env["GIT_ALTERNATE_OBJECT_DIRECTORIES"] = extra

    def run(
        self,
        *args: str,
        cwd: Optional[str] = None,
        env: Optional[Dict[str, str]] = None,
        input: Optional[bytes] = None,
        ok: Sequence[int] = (0,),
    ) -> subprocess.CompletedProcess:
        e = dict(self.env)
        if env:
            e.update(env)
        cmd = [
            "git",
            "-c", "core.fsmonitor=false",
            "-c", "core.hooksPath=" + os.devnull,
            "-c", "core.quotepath=false",
            "-c", "commit.gpgSign=false",
            "-c", "diff.autoRefreshIndex=false",
            *args,
        ]
        try:
            p = subprocess.run(
                cmd,
                cwd=cwd or self.path,
                env=e,
                input=input,
                stdin=subprocess.DEVNULL if input is None else None,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
        except OSError as exc:
            raise RadarError(f"cannot run git: {exc}") from exc
        if p.returncode not in ok:
            msg = decode(p.stderr).strip() or decode(p.stdout).strip() or f"exit code {p.returncode}"
            raise RadarError(f"git {' '.join(args[:3])} failed: {msg}")
        return p

    def text(self, *args: str, **kw) -> str:
        return decode(self.run(*args, **kw).stdout).rstrip("\n")

    def resolve(self, ref: str) -> Optional[str]:
        if not ref or ref.startswith("-"):
            return None
        p = self.run("rev-parse", "--verify", "--quiet", "--end-of-options", ref + "^{commit}", ok=(0, 1, 128))
        if p.returncode != 0:
            return None
        return decode(p.stdout).strip() or None

    def worktrees(self) -> List[dict]:
        raw = self.run("worktree", "list", "--porcelain", "-z").stdout
        result: List[dict] = []
        cur: dict = {}
        for part in raw.split(b"\0"):
            if not part:
                if cur:
                    result.append(cur)
                    cur = {}
                continue
            key, sep, value = decode(part).partition(" ")
            cur[key] = value if sep else True
        if cur:
            result.append(cur)
        return result

    def local_branches(self) -> List[str]:
        out = self.run("for-each-ref", "--format=%(refname)", "refs/heads").stdout
        return [decode(x)[len("refs/heads/"):] for x in out.splitlines() if x]

    def tree(self, commit: str) -> str:
        return self.text("rev-parse", commit + "^{tree}")

    def commit_tree(self, tree: str, parents: Iterable[str], message: str = "worktree-radar snapshot") -> str:
        args = ["commit-tree", tree, "--no-gpg-sign"]
        for p in parents:
            args += ["-p", p]
        args += ["-m", message]
        return self.text(*args)

    def merge_base(self, a: str, b: str) -> Optional[str]:
        p = self.run("merge-base", a, b, ok=(0, 1))
        return decode(p.stdout).strip() if p.returncode == 0 else None

    def is_ancestor(self, a: str, b: str) -> bool:
        return self.run("merge-base", "--is-ancestor", a, b, ok=(0, 1)).returncode == 0

    def ahead_behind(self, base: str, other: str) -> Tuple[int, int]:
        out = self.text("rev-list", "--left-right", "--count", base + "..." + other)
        left, right = out.split()
        return int(right), int(left)

    def merge(self, a: str, b: str) -> Tuple[str, List[str]]:
        p = self.run(
            "merge-tree", "--write-tree", "-z", "--name-only", "--no-messages",
            a, b, ok=(0, 1),
        )
        parts = split0(p.stdout)
        if not parts:
            raise RadarError("git merge-tree returned no tree")
        conflicts = list(dict.fromkeys(parts[1:]))
        if p.returncode == 1 and not conflicts:
            conflicts = ["<unknown>"]
        return parts[0], conflicts

    def snapshot(self, worktree: str, head: str, include_untracked: bool, nested: Iterable[str] = ()) -> Tuple[str, bool, List[str]]:
        """Return (commit, dirty, notes) for the working-tree state."""
        self._counter += 1
        index = self.tmp / f"index-{self._counter}"
        notes: List[str] = []
        original = self.text("rev-parse", "--path-format=absolute", "--git-path", "index", cwd=worktree)
        env = {"GIT_INDEX_FILE": str(index)}
        if os.path.isfile(original):
            shutil.copy2(original, index)
        else:
            self.run("read-tree", head, cwd=worktree, env=env)

        unmerged = self.run("ls-files", "-u", "-z", cwd=worktree, env=env).stdout
        if unmerged:
            notes.append("unresolved merge entries; the snapshot uses the current working-tree files")

        specs = ["."]
        root_real = os.path.realpath(worktree)
        for other in nested:
            other_real = os.path.realpath(other)
            try:
                rel = os.path.relpath(other_real, root_real)
            except ValueError:
                continue
            if rel != "." and rel != ".." and not rel.startswith(".." + os.sep):
                specs.append(":(exclude,literal)" + rel.replace(os.sep, "/"))

        if include_untracked:
            self.run("add", "-A", "--", *specs, cwd=worktree, env=env)
        else:
            self.run("add", "-u", cwd=worktree, env=env)
        tree = self.text("write-tree", cwd=worktree, env=env)
        if tree == self.tree(head):
            return head, False, notes
        return self.commit_tree(tree, [head]), True, notes

    def changes(self, old: str, new: str) -> List[dict]:
        raw = self.run(
            "diff", "--raw", "-z", "-M", "--no-abbrev", "--no-ext-diff", "--no-textconv",
            "--ignore-submodules=none", old, new, "--",
        ).stdout
        parts = raw.split(b"\0")
        result = []
        i = 0
        while i < len(parts):
            meta = decode(parts[i]).lstrip("\n")
            i += 1
            if not meta:
                continue
            if not meta.startswith(":"):
                raise RadarError(f"unexpected git diff output: {meta!r}")
            old_mode, new_mode, old_oid, new_oid, status = meta[1:].split()[:5]
            first = decode(parts[i]); i += 1
            path = first
            if status[0] in "RC":
                path = decode(parts[i]); i += 1
            result.append({
                "status": status[0],
                "path": path,
                "old_path": first,
                "old_mode": old_mode,
                "new_mode": new_mode,
                "old_oid": old_oid,
                "new_oid": new_oid,
            })
        return result

    def prefetch(self, oids: Iterable[str]) -> None:
        wanted = list(dict.fromkeys(
            o for o in oids if o and set(o) != {"0"} and o not in self._blobs
        ))
        if not wanted:
            return
        # Check sizes first so very large blobs are never loaded into memory.
        check = self.run(
            "cat-file", "--batch-check", input=encode("".join(o + "\n" for o in wanted))
        ).stdout
        small = []
        for line in decode(check).splitlines():
            fields = line.split()
            if len(fields) == 3 and fields[1] == "blob" and int(fields[2]) <= MAX_BLOB:
                small.append(fields[0])
            elif fields:
                self._blobs[fields[0]] = b""
        if not small:
            return
        out = self.run("cat-file", "--batch", input=encode("".join(o + "\n" for o in small))).stdout
        pos = 0
        while pos < len(out):
            end = out.index(b"\n", pos)
            header = decode(out[pos:end]).split()
            pos = end + 1
            if len(header) != 3:
                raise RadarError("unexpected git cat-file output")
            size = int(header[2])
            self._blobs[header[0]] = out[pos:pos + size]
            pos += size + 1

    def blob(self, oid: str) -> Optional[str]:
        if not oid or set(oid) == {"0"}:
            return ""
        self.prefetch([oid])
        data = self._blobs.get(oid, b"")
        if b"\0" in data:
            return None
        try:
            return data.decode("utf-8")
        except UnicodeDecodeError:
            return None


def content(repo: GitRepo, change: dict, side: str) -> Optional[str]:
    mode = change[side + "_mode"]
    if mode in ("160000", "120000"):
        return None if mode == "160000" else ""
    return repo.blob(change[side + "_oid"])
