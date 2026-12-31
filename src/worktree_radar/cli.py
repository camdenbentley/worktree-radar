"""Command-line interface."""
from __future__ import annotations

import argparse
import math
import json
import os
import sys
import tempfile
from pathlib import Path
from typing import List, Optional

from . import __version__
from .analysis import scan
from .config import CODES, CONFIG_NAME
from .gitrepo import GitRepo, RadarError
from .report import render


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="worktree-radar",
        description="Find conflicts between parallel Git branches and worktrees without changing the repository.",
        epilog="With no branches selected, every linked Git worktree is checked against the base and the others.",
    )
    p.add_argument("branches", nargs="*", metavar="BRANCH",
                   help="branches, revisions, or worktree paths to check")
    p.add_argument("-C", "--repo", default=".", metavar="DIR", help="run as if started in DIR")
    p.add_argument("-b", "--base", metavar="REF", help="integration base (default: config, main, master, or origin/HEAD)")
    p.add_argument("--all-branches", action="store_true", help="include all local branches and detached worktrees")
    modes = p.add_mutually_exclusive_group()
    modes.add_argument("--committed-only", action="store_true", help="ignore all uncommitted changes")
    modes.add_argument("--no-untracked", action="store_true", help="include tracked changes but ignore untracked files")
    p.add_argument("--exclude", action="append", default=[], metavar="GLOB",
                   help="suppress findings for matching paths; repeatable")
    p.add_argument("--config", metavar="FILE", help=f"read configuration from FILE (default: {CONFIG_NAME})")
    p.add_argument("--no-config", action="store_true", help="do not load an automatic configuration file")
    p.add_argument("--order", choices=("auto", "given"), default="auto",
                   help="integration plan order: auto prefers lower-risk merges; given keeps discovery/argument order")
    p.add_argument("--focus", metavar="BRANCH", help="show only findings involving this branch")
    p.add_argument("-f", "--format", choices=("text", "json", "markdown", "prompt"), default="text",
                   help="output format (default: text)")
    p.add_argument("-o", "--output", metavar="FILE", help="write the report to FILE instead of stdout")
    p.add_argument("--max-paths", type=int, default=8, metavar="N",
                   help="maximum paths shown per finding; 0 shows all (default: 8)")
    p.add_argument("--fail-on", choices=("error", "warning", "info", "never"),
                   help="minimum severity that makes the command exit with 1 (default: error)")
    p.add_argument("--watch", action="store_true", help="keep watching worktrees and rescan when they change")
    p.add_argument("--interval", type=float, default=None, metavar="SEC",
                   help="seconds between checks in watch mode (default: 2)")
    p.add_argument("--watch-count", type=int, default=None, metavar="N",
                   help="stop watch mode after N scans; 0 means unlimited (default: 0)")
    p.add_argument("--watch-every-scan", action="store_true",
                   help="print every watch-mode scan, even if the report is unchanged")
    actions = p.add_mutually_exclusive_group()
    actions.add_argument("--init-config", action="store_true",
                         help=f"create {CONFIG_NAME} in the current worktree root; never overwrites")
    actions.add_argument("--list-codes", action="store_true", help="list finding codes and exit")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return p


def atomic_write(path: str, text: str) -> None:
    target = Path(path)
    directory = target.parent if str(target.parent) else Path(".")
    fd, tmp = tempfile.mkstemp(prefix=".worktree-radar-", dir=str(directory))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp, str(target))
    except BaseException:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        raise


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.max_paths < 0:
        parser.error("--max-paths must be zero or greater")
    if args.config and args.no_config:
        parser.error("--config and --no-config cannot be used together")
    if not args.watch and (args.interval is not None or args.watch_count is not None or args.watch_every_scan):
        parser.error("--interval, --watch-count, and --watch-every-scan require --watch")
    if args.watch and (args.init_config or args.list_codes):
        parser.error("--watch cannot be combined with --init-config or --list-codes")
    if args.interval is not None and (not math.isfinite(args.interval) or args.interval < 0.1):
        parser.error("--interval must be a finite number of at least 0.1 seconds")
    if args.watch_count is not None and args.watch_count < 0:
        parser.error("--watch-count must be zero or greater")
    try:
        if args.list_codes:
            for name, (severity, description) in CODES.items():
                print(f"{name:<22} {severity:<8} {description}")
            return 0
        if args.init_config:
            with GitRepo(args.repo) as repo:
                target = Path(repo.root) / CONFIG_NAME
                from .analysis import detect_base
                base = detect_base(repo, args.base)
            data = {
                "base": base,
                "exclude": [],
                "lanes": {},
                "shared": [],
                "disable": [],
                "severity": {},
                "migration_dirs": [],
                "fail_on": "error",
            }
            try:
                with target.open("x", encoding="utf-8") as fh:
                    fh.write(json.dumps(data, indent=2) + "\n")
            except FileExistsError:
                raise RadarError(f"config already exists: {target}")
            print(f"Created {target}")
            return 0

        from .config import Config
        mode = "committed" if args.committed_only else "tracked" if args.no_untracked else "all"

        def run_scan():
            return scan(
                path=args.repo,
                base=args.base,
                branches=args.branches,
                all_branches=args.all_branches,
                mode=mode,
                order=args.order,
                focus=args.focus,
                config_path=args.config,
                config=Config() if args.no_config else None,
                exclude=args.exclude,
            )

        if args.watch:
            from .watch import timestamp, watch

            def run_watch_scan():
                current, current_cfg = run_scan()
                rendered = render(current, args.format, args.max_paths)
                return rendered, 1 if current.failed(args.fail_on or current_cfg.fail_on) else 0

            def emit(rendered, status):
                if args.output:
                    atomic_write(args.output, rendered)
                    print(f"worktree-radar: {timestamp()} updated {args.output}", file=sys.stderr, flush=True)
                    return
                if args.format == "json":
                    text = json.dumps(json.loads(rendered), ensure_ascii=False, separators=(",", ":")) + "\n"
                else:
                    print(f"worktree-radar: {timestamp()} report", file=sys.stderr, flush=True)
                    text = rendered
                try:
                    sys.stdout.write(text)
                except UnicodeEncodeError:
                    sys.stdout.buffer.write(text.encode("utf-8", "backslashreplace"))
                sys.stdout.flush()

            try:
                return watch(
                    args.repo, run_watch_scan, emit,
                    interval=args.interval if args.interval is not None else 2.0,
                    count=args.watch_count or 0, mode=mode,
                    config_path=args.config, no_config=args.no_config,
                    output=args.output, every_scan=args.watch_every_scan,
                )
            except BrokenPipeError:
                try:
                    devnull = os.open(os.devnull, os.O_WRONLY)
                    os.dup2(devnull, sys.stdout.fileno())
                    os.close(devnull)
                except OSError:
                    pass
                return 0

        report, cfg = run_scan()
        output = render(report, args.format, args.max_paths)
        if args.output:
            atomic_write(args.output, output)
        else:
            try:
                sys.stdout.write(output)
            except UnicodeEncodeError:
                sys.stdout.buffer.write(output.encode("utf-8", "backslashreplace"))
        return 1 if report.failed(args.fail_on or cfg.fail_on) else 0
    except (RadarError, OSError) as exc:
        print(f"worktree-radar: error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
