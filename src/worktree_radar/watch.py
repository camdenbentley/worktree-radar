"""Polling watch mode for commits, worktrees, and working-tree changes."""
from __future__ import annotations

import hashlib
import json
import os
import stat
import sys
import time
from datetime import datetime
from typing import Callable, List, Optional

from .config import CONFIG_NAME
from .gitrepo import GitRepo, RadarError, encode, split0
from .model import config_locations


def fingerprint(path: str, mode: str = "all", config_path: Optional[str] = None,
                no_config: bool = False, output: Optional[str] = None) -> str:
    h = hashlib.sha256()

    def add(value) -> None:
        data = value if isinstance(value, bytes) else encode(str(value))
        h.update(str(len(data)).encode("ascii") + b":")
        h.update(data)

    def file_state(p: str) -> None:
        add(p)
        try:
            st = os.lstat(p)
        except FileNotFoundError:
            add("missing")
            return
        except NotADirectoryError:
            add("missing")
            return
        add((st.st_mode, st.st_size, st.st_mtime_ns, st.st_ctime_ns, st.st_ino).__repr__())
        if stat.S_ISLNK(st.st_mode):
            try:
                add(os.readlink(p))
            except FileNotFoundError:
                add("missing")

    ignored_output = os.path.abspath(output) if output else None
    ignored_real = os.path.realpath(output) if output else None

    with GitRepo(path) as repo:
        add(repo.run("for-each-ref", "--format=%(refname)%00%(objectname)%00%(symref)").stdout)
        worktrees = repo.worktrees()
        for wt in worktrees:
            add(json.dumps(wt, sort_keys=True))
            directory = wt.get("worktree")
            if not isinstance(directory, str) or wt.get("bare") or not os.path.isdir(directory):
                continue
            if mode == "committed":
                continue
            untracked = "--untracked-files=no" if mode == "tracked" else "--untracked-files=all"
            result = repo.run("status", "--porcelain=v1", "-z", untracked, "--ignored=no",
                              "--ignore-submodules=none", cwd=directory, ok=(0, 128))
            add(result.returncode)
            records = split0(result.stdout)
            paths: List[str] = []
            i = 0
            while i < len(records):
                record = records[i]
                i += 1
                if len(record) < 4:
                    continue
                status, name = record[:2], record[3:]
                paths.append(name)
                if "R" in status or "C" in status:
                    if i < len(records):
                        paths.append(records[i])
                        i += 1
                p = os.path.join(directory, name)
                if ignored_output and (os.path.abspath(p) == ignored_output or os.path.realpath(p) == ignored_real):
                    paths.remove(name)
                    continue
                add(status)

            seen = set()
            for name in paths:
                if name in seen:
                    continue
                seen.add(name)
                file_state(os.path.join(directory, name))

        common = repo.text("rev-parse", "--path-format=absolute", "--git-common-dir")
        file_state(os.path.join(common, "info", "exclude"))
        if not no_config:
            configs = [config_path] if config_path else [
                os.path.join(d, CONFIG_NAME) for d in config_locations(repo)
            ]
            for p in configs:
                file_state(os.path.abspath(p))
    return h.hexdigest()


def watch(path: str, run_scan: Callable, emit: Callable[[str, int], None],
          interval: float = 2.0, count: int = 0, mode: str = "all",
          config_path: Optional[str] = None, no_config: bool = False,
          output: Optional[str] = None, every_scan: bool = False,
          sleep: Optional[Callable[[float], None]] = None) -> int:
    """Watch until interrupted or until count scans have been attempted."""
    wait = sleep or time.sleep

    def state() -> str:
        return fingerprint(path, mode, config_path, no_config, output)

    last_status = 2
    previous_output: Optional[str] = None
    previous_error: Optional[str] = None
    scans = 0
    try:
        previous = state()
        while True:
            try:
                rendered, status = run_scan()
            except (RadarError, OSError) as exc:
                if scans == 0:
                    raise
                last_status = 2
                message = str(exc)
                if message != previous_error:
                    print(f"worktree-radar: error: {message}; continuing to watch", file=sys.stderr, flush=True)
                previous_error = message
            else:
                last_status = status
                if every_scan or previous_output != rendered or previous_error is not None:
                    emit(rendered, status)
                previous_output = rendered
                previous_error = None
            scans += 1
            if count and scans >= count:
                return last_status

            while True:
                wait(interval)
                try:
                    current = state()
                except (RadarError, OSError) as exc:
                    current = "error:" + str(exc)
                if current != previous:
                    # Coalesce a short burst of edits before running another analysis.
                    for _ in range(3):
                        wait(min(0.25, interval / 4.0))
                        try:
                            following = state()
                        except (RadarError, OSError) as exc:
                            following = "error:" + str(exc)
                        if following == current:
                            break
                        current = following
                    previous = current
                    break
    except KeyboardInterrupt:
        print("worktree-radar: stopped watching", file=sys.stderr)
        return last_status


def timestamp() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")
