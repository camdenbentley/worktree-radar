from helpers import RepoTest
import json
import os
import subprocess
import sys
import unittest
import tempfile
from pathlib import Path

from worktree_radar import semantic as sem
from worktree_radar.config import Config, load_config, matches
from worktree_radar.gitrepo import RadarError
from worktree_radar.report import safe


class ConfigTests(unittest.TestCase):
    def load(self, data):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "c.json"
            p.write_text(data if isinstance(data, str) else json.dumps(data))
            return load_config(str(p), [])

    def test_globs(self):
        cases = [
            ("README.md", "README.md", True),
            ("docs/README.md", "README.md", True),
            ("src/a.py", "src/*.py", True),
            ("src/deep/a.py", "src/*.py", False),
            ("src/deep/a.py", "src/**/*.py", True),
            ("src/a.py", "src/**/*.py", True),
            ("src/deep/a.py", "src/**", True),
            ("src/deep/a.py", "src/", True),
            ("src", "src/**", True),
            ("a/b.lock", "*.lock", True),
            ("src/a1", "src/a?", True),
            ("src/a1", "src/a[0-9]", True),
            ("src/ax", "src/a[!x]", False),
            ("other/src/a", "/src/a", False),
            ("src/a", "./src/a", True),
        ]
        for path, pattern, expected in cases:
            with self.subTest(path=path, pattern=pattern):
                self.assertEqual(matches(path, [pattern]), expected)

    def test_invalid_configs(self):
        bad = [
            "{",
            [],
            {"unknown": 1},
            {"base": 3},
            {"exclude": "x"},
            {"exclude": [""]},
            {"lanes": []},
            {"lanes": {"a": "src"}},
            {"disable": ["NOPE"]},
            {"severity": {"MERGE_CONFLICT": "fatal"}},
            {"severity": []},
            {"severity": {"NOPE": "info"}},
            {"fail_on": "always"},
        ]
        for data in bad:
            with self.subTest(data=data):
                with self.assertRaises(RadarError):
                    self.load(data)

    def test_missing_explicit_config(self):
        with self.assertRaises(RadarError):
            load_config("/nonexistent/worktree-radar.json", [])

    def test_exact_lane_overrides_wildcard(self):
        c = Config(lanes={"a": ["x"], "*": ["y"]}, shared=["z"])
        self.assertEqual(c.allowed("a"), ["x", "z"])
        self.assertEqual(c.allowed("b"), ["y", "z"])


class SemanticTests(unittest.TestCase):
    def test_diff_hunks(self):
        self.assertEqual(sem.diff_lines("a\n", "a\n"), [])
        hs = sem.diff_lines("a\nb\nc\n", "a\nB\nc\nd\n")
        self.assertEqual([(h.i1, h.i2, h.j1, h.j2) for h in hs], [(1, 2, 1, 2), (3, 3, 3, 4)])
        self.assertEqual(sem.describe_hunk(hs[0]), "line 2")
        self.assertEqual(sem.describe_hunk(hs[1]), "insertion before line 4")

    def test_overlap_ranges(self):
        h = lambda a, b: sem.Hunk(a, b, a, b)
        self.assertTrue(sem.overlaps(h(1, 3), h(2, 4)))
        self.assertFalse(sem.overlaps(h(1, 2), h(2, 3)))
        self.assertTrue(sem.overlaps(h(2, 2), h(2, 2)))
        self.assertTrue(sem.overlaps(h(2, 2), h(1, 3)))
        self.assertFalse(sem.overlaps(h(4, 5), h(1, 1)))

    def test_large_diff(self):
        a = "".join(f"a{i}\n" for i in range(7000))
        b = "".join(f"b{i}\n" for i in range(7000))
        self.assertEqual(len(sem.diff_lines(a, b)), 1)

    def test_javascript_definitions(self):
        d = sem.definitions("a.ts", "export function load(id) {}\nexport class Store {}\nconst run = (a, b) => a;\nexport interface Item {}\n")
        self.assertEqual(set(d), {"load", "Store", "run", "Item"})

    def test_other_languages(self):
        self.assertIn("Serve", sem.definitions("a.go", "func (s *S) Serve(w int) {}\n"))
        self.assertIn("run", sem.definitions("a.rs", "pub fn run(x: u8) {}\n"))
        self.assertIn("save", sem.definitions("a.rb", "def save(x)\nend\n"))
        self.assertIsNone(sem.definitions("a.txt", "hello"))

    def test_python_defaults(self):
        d = sem.definitions("a.py", "def f(a, b=2, *args, c=3, **kw):\n pass\n")
        self.assertEqual(sem.readable_signature(d["f"][0].signature), "a, b=2, *args, c=3, **kw")

    def test_dependency_parsers(self):
        self.assertEqual(sem.dependencies("requirements-dev.txt", "# c\nFoo_Bar[x]==1.0\n-r other.txt\n"),
                         {"dependencies:foo-bar": "[x]==1.0"})
        py = '[project]\ndependencies = [\n "requests>=2",\n "rich"\n]\n[project.optional-dependencies]\ndev=["pytest"]\n'
        self.assertEqual(sem.dependencies("pyproject.toml", py),
                         {"dependencies:requests": ">=2", "dependencies:rich": "", "optional.dev:pytest": ""})
        self.assertEqual(sem.dependencies("Cargo.toml", '[dependencies]\nserde = "1"\n'),
                         {"dependencies:serde": "1"})
        self.assertEqual(sem.dependencies("go.mod", "module x\nrequire (\n example.com/a v1.0.0\n)\nrequire example.com/b v2.0.0\n"),
                         {"dependencies:example.com/a": "v1.0.0", "dependencies:example.com/b": "v2.0.0"})
        self.assertEqual(sem.dependencies("package.json", "invalid"), {})

    def test_fallback_toml(self):
        original = sem.tomllib
        try:
            sem.tomllib = None
            py = '[project]\ndependencies = [\n "requests>=2",\n]\n[tool.poetry.dependencies]\nflask = "3"\n'
            self.assertEqual(sem.dependencies("pyproject.toml", py),
                             {"dependencies:requests": ">=2", "poetry.dependencies:flask": "3"})
        finally:
            sem.tomllib = original

    def test_migration_patterns(self):
        self.assertEqual(sem.migration("db/migrate/20240101_create.sql", []).number, "20240101")
        self.assertEqual(sem.migration("prisma/migrations/2024_init/migration.sql", []).unit,
                         "prisma/migrations/2024_init")
        self.assertEqual(sem.migration("alembic/versions/003_x.py", []).number, "3")
        self.assertEqual(sem.migration("migrations/V7__init.sql", []).number, "7")
        self.assertEqual(sem.migration("migrations/001_x.up.sql", []).unit,
                         sem.migration("migrations/001_x.down.sql", []).unit)
        self.assertIsNone(sem.migration("migrations/__init__.py", []))
        self.assertIsNone(sem.migration("src/001_x.py", []))
        self.assertIsNone(sem.migration("migrations/Vector/x", []))

    def test_file_references(self):
        self.assertTrue(sem.file_reference("from shop import pricing", "shop/pricing.py"))
        self.assertTrue(sem.file_reference("from .pricing import x", "shop/pricing.py"))
        self.assertTrue(sem.file_reference("import x from './pricing';", "shop/pricing.ts"))
        self.assertTrue(sem.file_reference("const p = require('../shop/pricing')", "shop/pricing.js"))
        self.assertFalse(sem.file_reference("open('myconfig.json')", "config.json"))
        self.assertFalse(sem.file_reference("import pricing_extra", "pricing.py"))
        self.assertFalse(sem.file_reference("print('pricing')", "pricing.py"))


class CliTests(RepoTest):
    def setUp(self):
        super().setUp()
        self.branch("a", {"app.txt": self.lines(l1="a\n")})
        self.branch("b", {"app.txt": self.lines(l20="b\n")})
        self.branch("c", {"app.txt": self.lines(l1="c\n")})

    def test_json_and_exit_codes(self):
        status, out, err = self.cli("a", "c", "--format", "json")
        self.assertEqual(status, 1)
        data = json.loads(out)
        self.assertEqual(data["schema_version"], 1)
        self.assertEqual(data["summary"]["error"], 1)
        self.assertEqual(err, "")
        self.assertEqual(self.cli("a", "b")[0], 0)
        self.assertEqual(self.cli("a", "b", "--fail-on", "info")[0], 1)
        self.assertEqual(self.cli("a", "c", "--fail-on", "never")[0], 0)

    def test_markdown_and_prompt(self):
        status, out, _ = self.cli("a", "c", "-f", "markdown")
        self.assertIn("# Worktree radar", out)
        self.assertIn("MERGE_CONFLICT", out)
        status, out, _ = self.cli("a", "c", "-f", "prompt", "--focus", "c")
        self.assertIn("Review integration risks for branch c", out)
        self.assertIn("Do not merge", out)

    def test_output_file(self):
        out = self.tmp / "report.md"
        status, stdout, _ = self.cli("a", "b", "-f", "markdown", "-o", str(out))
        self.assertEqual(status, 0)
        self.assertEqual(stdout, "")
        self.assertIn("FILE_OVERLAP", out.read_text())

    def test_config_severity_disable_and_no_config(self):
        self.configure({"severity": {"FILE_OVERLAP": "warning"}, "fail_on": "warning"})
        status, out, _ = self.cli("a", "b", "--committed-only")
        self.assertEqual(status, 1)
        self.assertIn("WARNING FILE_OVERLAP", out)
        self.assertEqual(self.cli("a", "b", "--committed-only", "--no-config")[0], 0)
        self.configure({"disable": ["FILE_OVERLAP"]})
        self.assertNotIn("FILE_OVERLAP", self.cli("a", "b")[1])

    def test_config_fallback_from_main_worktree(self):
        self.configure({"disable": ["FILE_OVERLAP"]})
        wt = self.tmp / "a"
        self.git("worktree", "add", "-q", str(wt), "a")
        from worktree_radar import scan
        r, cfg = scan(str(wt), branches=["a", "b"])
        self.assertIsNotNone(cfg.source)
        self.assertEqual(r.findings, [])

    def test_init_config_refuses_overwrite(self):
        status, out, _ = self.cli("--init-config")
        self.assertEqual(status, 0)
        p = self.root / ".worktree-radar.json"
        original = p.read_text()
        self.assertEqual(json.loads(original)["base"], "main")
        self.assertEqual(self.cli("--init-config")[0], 2)
        self.assertEqual(p.read_text(), original)

    def test_errors(self):
        status, out, err = self.cli("missing")
        self.assertEqual(status, 2)
        self.assertIn("unknown branch", err)
        self.assertEqual(self.cli("--focus", "missing", "a")[0], 2)
        self.assertEqual(self.cli("--max-paths", "-1")[0], 2)
        self.assertEqual(self.cli("--config", "x", "--no-config")[0], 2)
        self.assertEqual(self.cli("--committed-only", "--no-untracked")[0], 2)

    def test_list_codes_and_version(self):
        self.assertIn("MIGRATION_COLLISION", self.cli("--list-codes")[1])
        status, out, _ = self.cli("--version")
        self.assertEqual(status, 0)
        self.assertIn("worktree-radar", out)

    def test_max_paths(self):
        self.branch("x", {"one": "1", "two": "1"})
        self.branch("y", {"one": "2", "two": "2"})
        out = self.cli("x", "y", "--max-paths", "1")[1]
        self.assertIn("(+1 more)", out)
        out = self.cli("x", "y", "--max-paths", "0")[1]
        self.assertNotIn("more)", out)

    def test_escape_control_characters(self):
        self.assertEqual(safe("a\nb\x1b[31m"), "a\\nb\\x1b[31m")

    def test_module_entrypoint(self):
        env = dict(os.environ)
        env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1] / "src")
        p = subprocess.run([sys.executable, "-m", "worktree_radar", "-C", str(self.root), "a", "b"],
                           env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.assertEqual(p.returncode, 0, p.stderr.decode())
        self.assertIn(b"FILE_OVERLAP", p.stdout)
