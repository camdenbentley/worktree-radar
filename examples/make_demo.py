#!/usr/bin/env python3
"""Create a disposable Git repository with four parallel agent worktrees.

Usage: python3 examples/make_demo.py /tmp/worktree-radar-demo
The destination must not exist. Nothing outside the destination is changed.
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__.strip(), file=sys.stderr)
        return 2
    dest = Path(sys.argv[1]).absolute()
    if dest.exists():
        print(f"destination already exists: {dest}", file=sys.stderr)
        return 2
    repo = dest / "repo"
    repo.mkdir(parents=True)
    env = dict(os.environ)
    for key in list(env):
        if key.startswith("GIT_"):
            env.pop(key)
    env.update({
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_DATE": "2026-12-31T09:00:00+0000",
        "GIT_COMMITTER_DATE": "2026-12-31T09:00:00+0000",
    })

    def git(*args: str, cwd: Path = repo) -> None:
        subprocess.run(["git", *args], cwd=str(cwd), env=env, check=True,
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def write(root: Path, name: str, text: str) -> None:
        p = root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")

    git("init", "-q", "-b", "main")
    git("config", "user.name", "Demo")
    git("config", "user.email", "demo@example.com")
    git("config", "commit.gpgsign", "false")

    write(repo, "shop/pricing.py",
          "TAX_RATE = 0.08\n\n\n"
          "def price_for(item):\n"
          "    return item['price']\n\n\n"
          "def legacy_discount(value):\n"
          "    return value * 0.9\n")
    write(repo, "shop/legacy.py", "def old_total(values):\n    return sum(values)\n")
    write(repo, "shop/reader.py",
          "import json\n\n\n"
          "def load_limits():\n"
          "    with open('data/limits.json') as fh:\n"
          "        return json.load(fh)\n")
    write(repo, "shop/settings.py", "RETRIES = 3\n\nTIMEOUT = 10\n\nDEBUG = False\n\nPAGE_SIZE = 20\n")
    write(repo, "data/limits.json", '{"max_items": 10}\n')
    write(repo, "requirements.txt", "requests==2.31.0\n")
    write(repo, "README.md", "# Demo shop\n")
    git("add", "-A")
    git("commit", "-qm", "Initial demo project")

    trees = {}
    for name in ("pricing", "checkout", "limits", "docs"):
        path = dest / name
        git("worktree", "add", "-q", "-b", "agent/" + name, str(path))
        trees[name] = path

    p = trees["pricing"]
    write(p, "shop/pricing.py",
          "TAX_RATE = 0.08\n\n\n"
          "def price_for(item, currency):\n"
          "    return item['prices'][currency]\n")
    (p / "shop/legacy.py").unlink()
    write(p, "db/migrations/0012_add_currency.sql", "ALTER TABLE items ADD COLUMN currency TEXT;\n")
    write(p, "requirements.txt", "requests==2.32.0\n")
    write(p, "shop/settings.py", "RETRIES = 5\n\nTIMEOUT = 10\n\nDEBUG = False\n\nPAGE_SIZE = 20\n")

    c = trees["checkout"]
    write(c, "shop/checkout.py",
          "from shop.pricing import price_for\n"
          "from shop.legacy import old_total\n\n\n"
          "def checkout(items):\n"
          "    return old_total([price_for(item) for item in items])\n")
    write(c, "requirements.txt", "requests==2.31.1\n")
    write(c, "shop/settings.py", "RETRIES = 3\n\nTIMEOUT = 10\n\nDEBUG = False\n\nPAGE_SIZE = 50\n")

    lim = trees["limits"]
    write(lim, "shop/reader.py",
          "import json\n\n\n"
          "def load_limits():\n"
          "    with open('data/limits.json') as fh:\n"
          "        data = json.load(fh)\n"
          "    unknown = set(data) - {'max_items'}\n"
          "    if unknown:\n"
          "        raise ValueError(sorted(unknown))\n"
          "    return data\n")

    d = trees["docs"]
    write(d, "README.md", "# Demo shop\n\nRun the tests with pytest.\n")

    for path in trees.values():
        git("add", "-A", cwd=path)
        git("commit", "-qm", "Agent changes", cwd=path)

    # Uncommitted and untracked work is included by default.
    write(lim, "db/migrations/0012_add_limits.sql", "CREATE TABLE limits (id INTEGER);\n")
    write(p, "data/limits.json", '{"max_items": 10, "max_weight": 20}\n')

    config_src = Path(__file__).with_name("worktree-radar.json")
    write(repo, ".worktree-radar.json", config_src.read_text(encoding="utf-8"))
    git("add", ".worktree-radar.json")
    git("commit", "-qm", "Add worktree radar configuration")

    print(repo)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
