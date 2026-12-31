from helpers import RepoTest
import json

from worktree_radar.config import Config


class MergeTests(RepoTest):
    def test_independent_changes_are_clean(self):
        self.branch("a", {"a.txt": "a\n"})
        self.branch("b", {"b.txt": "b\n"})
        r = self.scan("a", "b")
        self.assertEqual(r.findings, [])
        self.assertEqual([s["status"] for s in r.plan], ["clean", "clean"])

    def test_conflicting_edits(self):
        self.branch("a", {"app.txt": self.lines(l3="a\n")})
        self.branch("b", {"app.txt": self.lines(l3="b\n")})
        fs = self.find(self.scan("a", "b"), "MERGE_CONFLICT")
        self.assertEqual(len(fs), 1)
        self.assertEqual(fs[0].branches, ["a", "b"])
        self.assertEqual(fs[0].paths, ["app.txt"])

    def test_conflict_with_advanced_base(self):
        self.branch("a", {"app.txt": self.lines(l3="a\n")})
        self.write("app.txt", self.lines(l3="main\n"))
        self.commit()
        fs = self.find(self.scan("a"), "MERGE_CONFLICT")
        self.assertEqual(fs[0].branches, ["main", "a"])

    def test_clean_overlap_is_informational(self):
        self.branch("a", {"app.txt": self.lines(l1="a\n")})
        self.branch("b", {"app.txt": self.lines(l20="b\n")})
        r = self.scan("a", "b")
        self.assertEqual(self.codes(r), ["FILE_OVERLAP"])
        self.assertEqual(r.findings[0].severity, "info")

    def test_identical_changes(self):
        self.branch("a", {"app.txt": self.lines(l1="same\n")})
        self.branch("b", {"app.txt": self.lines(l1="same\n")})
        fs = self.find(self.scan("a", "b"), "FILE_OVERLAP")
        self.assertEqual(len(fs), 1)
        self.assertIn("same resulting change", fs[0].message)

    def test_delete_modify_conflict(self):
        self.branch("a", {"app.txt": None})
        self.branch("b", {"app.txt": "changed\n"})
        self.assertIn("app.txt", self.find(self.scan("a", "b"), "MERGE_CONFLICT")[0].paths)

    def test_stacked_branches_have_no_false_conflicts(self):
        self.branch("a", {"app.txt": self.lines(l1="a\n")})
        self.branch("b", {"b.txt": "b\n"}, start="a")
        r = self.scan("a", "b")
        self.assertEqual(r.findings, [])

    def test_already_merged_branch(self):
        self.branch("a", {"a.txt": "a\n"})
        self.git("merge", "-q", "--ff-only", "a")
        r = self.scan("a")
        self.assertEqual(r.findings, [])
        self.assertEqual(r.plan[0]["status"], "nothing")

    def test_unrelated_history(self):
        self.git("checkout", "-q", "--orphan", "orphan")
        self.git("rm", "-q", "-rf", ".")
        self.write("other.txt", "other\n")
        self.commit("orphan")
        self.git("checkout", "-q", "main")
        r = self.scan("orphan")
        self.assertIn("UNRELATED", self.codes(r))
        self.assertEqual(r.plan[0]["status"], "deferred")

    def test_auto_plan_reorders_and_defers(self):
        self.write("app.txt", self.lines(l1="main\n"))
        # Create branches from the current main.
        self.commit()
        self.branch("a", {"app.txt": self.lines(l1="a\n")})
        self.write("app.txt", self.lines(l1="main again\n"))
        self.commit()
        self.branch("b", {"b.txt": "b\n"})
        given = self.scan("a", "b", order="given")
        self.assertEqual([s["branch"] for s in given.plan], ["a", "b"])
        auto = self.scan("a", "b", order="auto")
        self.assertEqual([s["branch"] for s in auto.plan], ["b", "a"])
        self.assertEqual([s["status"] for s in auto.plan], ["clean", "deferred"])

    def test_plan_does_not_duplicate_pairwise_conflicts(self):
        self.branch("a", {"app.txt": "a\n"})
        self.branch("b", {"app.txt": "b\n"})
        r = self.scan("a", "b")
        self.assertEqual(self.codes(r), ["MERGE_CONFLICT"])
        self.assertEqual([s["status"] for s in r.plan], ["clean", "deferred"])

    def test_combined_three_branch_conflict(self):
        # Each pair changes directories/files; construct a conflict that only appears
        # after two branches have been combined is uncommon, but sequential planning
        # must at least report every conflict that exists.
        self.branch("a", {"shared/a.txt": "a\n"})
        self.branch("b", {"shared/b.txt": "b\n"})
        self.branch("c", {"shared": "file\n"})
        r = self.scan("a", "b", "c", order="given")
        self.assertEqual([s["status"] for s in r.plan], ["clean", "clean", "deferred"])
        self.assertTrue(self.find(r, "MERGE_CONFLICT"))

    def test_focus(self):
        self.branch("a", {"app.txt": "a\n"})
        self.branch("b", {"app.txt": "b\n"})
        self.branch("c", {"x.txt": "c\n"})
        self.assertEqual(self.scan("a", "b", "c", focus="c").findings, [])
        self.assertEqual(len(self.scan("a", "b", "c", focus="a").findings), 1)

    def test_exclusions(self):
        self.branch("a", {"app.txt": "a\n"})
        self.branch("b", {"app.txt": "b\n"})
        self.assertEqual(self.scan("a", "b", exclude=["app.txt"]).findings, [])

    def test_scan_does_not_mutate_config(self):
        cfg = Config()
        self.scan(config=cfg, exclude=["x"])
        self.assertEqual(cfg.exclude, [])

    def test_stats_and_rename(self):
        self.git("checkout", "-q", "-b", "a")
        self.git("mv", "app.txt", "renamed.txt")
        self.write("new.txt", "one\ntwo\n")
        self.commit()
        self.git("checkout", "-q", "main")
        d = self.scan("a").branches[0].to_dict()
        files = {f["path"]: f for f in d["files"]}
        self.assertEqual(files["renamed.txt"]["old_path"], "app.txt")
        self.assertEqual(files["renamed.txt"]["status"], "R")
        self.assertEqual(d["added"], 2)


class SemanticIntegrationTests(RepoTest):
    def test_migration_collision(self):
        self.branch("a", {"db/migrations/0012_users.sql": "a"})
        self.branch("b", {"db/migrations/0012_orders.sql": "b"})
        fs = self.find(self.scan("a", "b"), "MIGRATION_COLLISION")
        self.assertEqual(len(fs), 1)
        self.assertEqual(fs[0].severity, "error")
        self.assertIn("0012", fs[0].message)

    def test_migrations_in_different_directories(self):
        self.branch("a", {"one/migrations/0001_a.py": "a"})
        self.branch("b", {"two/migrations/0001_b.py": "b"})
        self.assertFalse(self.find(self.scan("a", "b"), "MIGRATION_COLLISION"))

    def test_distinct_migration_numbers(self):
        self.branch("a", {"migrations/0001_a.py": "a"})
        self.branch("b", {"migrations/0002_b.py": "b"})
        self.assertFalse(self.find(self.scan("a", "b"), "MIGRATION_COLLISION"))

    def test_migration_collision_with_base(self):
        self.branch("a", {"migrations/0001_a.py": "a"})
        self.write("migrations/0001_main.py", "main")
        self.commit()
        fs = self.find(self.scan("a"), "MIGRATION_COLLISION")
        self.assertEqual(fs[0].branches, ["main", "a"])

    def test_custom_migration_directory(self):
        self.branch("a", {"schema/010_a.sql": "a"})
        self.branch("b", {"schema/010_b.sql": "b"})
        cfg = Config(migration_dirs=["schema"])
        self.assertFalse(self.find(self.scan("a", "b"), "MIGRATION_COLLISION"))
        self.assertTrue(self.find(self.scan("a", "b", config=cfg), "MIGRATION_COLLISION"))

    def test_identical_migration_is_not_collision(self):
        self.branch("a", {"migrations/0001_a.sql": "a"})
        self.branch("b", {"migrations/0001_a.sql": "a"})
        self.assertFalse(self.find(self.scan("a", "b"), "MIGRATION_COLLISION"))

    def test_lockfile_and_manifest_overlap(self):
        self.branch("a", {"web/package.json": json.dumps({"dependencies": {"react": "18"}})})
        self.branch("b", {"web/package-lock.json": '{"lockfileVersion": 3}\n'})
        fs = self.find(self.scan("a", "b"), "DEPENDENCY_OVERLAP")
        self.assertEqual(len(fs), 1)
        self.assertEqual(set(fs[0].paths), {"web/package.json", "web/package-lock.json"})

    def test_different_dependency_ecosystems(self):
        self.branch("a", {"Cargo.lock": "a"})
        self.branch("b", {"yarn.lock": "b"})
        self.assertFalse(self.find(self.scan("a", "b"), "DEPENDENCY_OVERLAP"))

    def test_dependency_version_conflict(self):
        self.write("package.json", json.dumps({"dependencies": {"alpha": "1", "beta": "1"}}, indent=2))
        self.commit()
        self.branch("a", {"package.json": json.dumps({"dependencies": {"alpha": "2", "beta": "1"}}, indent=2)})
        self.branch("b", {"package.json": json.dumps({"dependencies": {"beta": "1"}}, indent=2)})
        fs = self.find(self.scan("a", "b"), "DEPENDENCY_VERSION")
        self.assertEqual(len(fs), 1)
        self.assertIn("removed", fs[0].message)

    def test_same_dependency_change_is_not_version_conflict(self):
        self.branch("a", {"requirements.txt": "requests==2\naaa\n"})
        self.branch("b", {"requirements.txt": "requests==2\nbbb\n"})
        self.assertFalse(self.find(self.scan("a", "b"), "DEPENDENCY_VERSION"))

    def test_changed_python_signature(self):
        self.branch("a", {"calc.py": "def calculate(x, y):\n    return x + y\n\n\ndef unchanged():\n    return 0\n"})
        self.branch("b", {"use.py": "from calc import calculate\nprint(calculate(1))\n"})
        fs = self.find(self.scan("a", "b"), "API_CHANGE")
        self.assertEqual(len(fs), 1)
        self.assertIn("(x) to (x, y)", fs[0].message)

    def test_removed_function(self):
        self.branch("a", {"calc.py": "def unchanged():\n    return 0\n"})
        self.branch("b", {"use.py": "import calc\nprint(calc.calculate(1))\n"})
        fs = self.find(self.scan("a", "b"), "API_CHANGE")
        self.assertEqual(len(fs), 1)
        self.assertIn("removed function calculate", fs[0].message)

    def test_body_only_change_is_not_api_change(self):
        self.branch("a", {"calc.py": "def calculate(x):\n    return x + 2\n\n\ndef unchanged():\n    return 0\n"})
        self.branch("b", {"use.py": "print(calculate(1))\n"})
        self.assertFalse(self.find(self.scan("a", "b"), "API_CHANGE"))

    def test_comment_does_not_count_as_use(self):
        self.branch("a", {"calc.py": ""})
        self.branch("b", {"use.py": "# calculate was here\nvalue = 1\n"})
        self.assertFalse(self.find(self.scan("a", "b"), "API_CHANGE"))

    def test_moved_function(self):
        self.git("checkout", "-q", "-b", "a")
        self.write("calc.py", "def unchanged():\n    return 0\n")
        self.write("moved.py", "def calculate(x):\n    return x + 1\n")
        self.commit()
        self.git("checkout", "-q", "main")
        self.branch("b", {"use.py": "print(calculate(1))\n"})
        fs = self.find(self.scan("a", "b"), "API_CHANGE")
        self.assertIn("moved.py", fs[0].message)

    def test_renamed_file_reference(self):
        self.git("checkout", "-q", "-b", "a")
        self.git("mv", "data/config.json", "data/settings.json")
        self.commit()
        self.git("checkout", "-q", "main")
        self.branch("b", {"load.py": "open('data/config.json')\n"})
        fs = self.find(self.scan("a", "b"), "REMOVED_FILE")
        self.assertEqual(len(fs), 1)
        self.assertIn("renamed", fs[0].message)

    def test_deleted_module_import(self):
        self.branch("a", {"calc.py": None})
        self.branch("b", {"load.py": "import calc\n"})
        self.assertEqual(len(self.find(self.scan("a", "b"), "REMOVED_FILE")), 1)

    def test_cross_file_data_reference(self):
        self.write("reader.py", "PATH = 'data/config.json'\n\ndef read():\n    return open(PATH).read()\n")
        self.commit()
        self.branch("a", {"data/config.json": '{"enabled": false}\n'})
        self.branch("b", {"reader.py": "PATH = 'data/config.json'\n\ndef read():\n    return open(PATH).read().strip()\n"})
        fs = self.find(self.scan("a", "b"), "CROSS_FILE")
        self.assertEqual(len(fs), 1)
        self.assertEqual(fs[0].paths, ["data/config.json", "reader.py"])

    def test_case_collision(self):
        self.branch("a", {"Docs/Readme.md": "a"})
        self.branch("b", {"docs/readme.md": "b"})
        self.assertEqual(len(self.find(self.scan("a", "b"), "CASE_COLLISION")), 1)

    def test_invalid_python_does_not_crash(self):
        self.branch("a", {"calc.py": "def broken(:\n"})
        self.branch("b", {"use.py": "calculate(1)\n"})
        self.assertEqual(self.find(self.scan("a", "b"), "API_CHANGE"), [])


class LaneTests(RepoTest):
    def test_lane_violation(self):
        self.branch("agent/ui", {"ui/view.txt": "x", "server/app.py": "x", "tests/test_x.py": "x"})
        cfg = Config(lanes={"agent/ui": ["ui/**"]}, shared=["tests/**"])
        fs = self.find(self.scan("agent/ui", config=cfg), "OUT_OF_SCOPE")
        self.assertEqual(len(fs), 1)
        self.assertEqual(fs[0].paths, ["server/app.py"])

    def test_rename_out_of_lane(self):
        self.git("checkout", "-q", "-b", "a")
        self.git("mv", "app.txt", "allowed.txt")
        self.commit()
        self.git("checkout", "-q", "main")
        cfg = Config(lanes={"a": ["allowed.txt"]})
        self.assertEqual(self.find(self.scan("a", config=cfg), "OUT_OF_SCOPE")[0].paths, ["app.txt"])

    def test_lane_with_glob_and_unassigned_branch(self):
        self.branch("agent/a", {"a.txt": "a"})
        self.branch("other", {"a2.txt": "a"})
        cfg = Config(lanes={"agent/*": ["src/**"]})
        fs = self.find(self.scan("agent/a", "other", config=cfg), "OUT_OF_SCOPE")
        self.assertEqual([f.branches for f in fs], [["agent/a"]])
