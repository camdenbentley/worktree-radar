import contextlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from worktree_radar import scan
from worktree_radar.cli import main
from worktree_radar.config import Config


class RepoTest(unittest.TestCase):
    def setUp(self):
        self._temp = tempfile.TemporaryDirectory(prefix="wr-test-")
        self.tmp = Path(self._temp.name)
        self.root = self.tmp / "repo"
        self.root.mkdir()
        self._saved = {}
        for key in list(os.environ):
            if key.startswith("GIT_"):
                self._saved[key] = os.environ.pop(key)
        for key, value in {
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_CONFIG_NOSYSTEM": "1",
        }.items():
            os.environ[key] = value
        self.addCleanup(self.cleanup)
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.com")
        self.git("config", "commit.gpgsign", "false")
        self.write("app.txt", "".join(f"line {i}\n" for i in range(1, 21)))
        self.write("calc.py", "def calculate(x):\n    return x + 1\n\n\ndef unchanged():\n    return 0\n")
        self.write("data/config.json", '{"enabled": true}\n')
        self.write(".gitignore", "*.ignored\n")
        self.commit("initial")

    def cleanup(self):
        for key in list(os.environ):
            if key.startswith("GIT_"):
                os.environ.pop(key)
        os.environ.update(self._saved)
        self._temp.cleanup()

    def git(self, *args, cwd=None, check=True):
        p = subprocess.run(
            ["git", *args], cwd=str(cwd or self.root),
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        if check and p.returncode:
            raise AssertionError(f"git {args}: {p.stderr.decode(errors='replace')}")
        return p.stdout.decode("utf-8", errors="surrogateescape").strip()

    def write(self, name, text, cwd=None):
        p = Path(cwd or self.root) / name
        p.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(text, bytes):
            p.write_bytes(text)
        else:
            p.write_text(text, encoding="utf-8")
        return p

    def commit(self, message="change", cwd=None):
        self.git("add", "-A", cwd=cwd)
        self.git("commit", "-qm", message, cwd=cwd)

    def branch(self, name, changes=None, start="main"):
        self.git("checkout", "-q", "-b", name, start)
        for path, text in (changes or {}).items():
            if text is None:
                (self.root / path).unlink()
            else:
                self.write(path, text)
        self.commit(name)
        self.git("checkout", "-q", "main")

    def worktree(self, name, start="main"):
        path = self.tmp / name.replace("/", "-")
        self.git("worktree", "add", "-q", "-b", name, str(path), start)
        return path

    def scan(self, *branches, **kwargs):
        if branches:
            kwargs["branches"] = list(branches)
        report, _ = scan(str(self.root), **kwargs)
        return report

    def codes(self, report):
        return [f.code for f in report.findings]

    def find(self, report, code):
        return [f for f in report.findings if f.code == code]

    def cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                status = main(["-C", str(self.root), *args])
            except SystemExit as exc:
                status = exc.code
        return status, out.getvalue(), err.getvalue()

    def configure(self, data):
        return self.write(".worktree-radar.json", json.dumps(data))

    def lines(self, **replacements):
        return "".join(
            replacements.get(f"l{i}", f"line {i}\n") for i in range(1, 21)
        )
