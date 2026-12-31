from helpers import RepoTest
import hashlib
import os
import shutil
from pathlib import Path

from worktree_radar.gitrepo import RadarError


class DiscoveryTests(RepoTest):
    def test_single_worktree_is_empty(self):
        r = self.scan()
        self.assertEqual(r.branches, [])
        self.assertEqual(r.findings, [])
        self.assertTrue(r.notes)

    def test_discovers_linked_worktrees(self):
        a = self.worktree("agent/a")
        self.worktree("agent/b")
        r = self.scan()
        self.assertEqual([b.name for b in r.branches], ["agent/a", "agent/b"])
        self.assertEqual(os.path.realpath(r.branches[0].worktree), os.path.realpath(a))

    def test_explicit_branches_only(self):
        self.branch("a", {"a.txt": "a"})
        self.branch("b", {"b.txt": "b"})
        r = self.scan("b")
        self.assertEqual([b.name for b in r.branches], ["b"])

    def test_all_branches(self):
        self.branch("a", {"a.txt": "a"})
        self.branch("b", {"b.txt": "b"})
        self.assertEqual({b.name for b in self.scan(all_branches=True).branches}, {"a", "b"})

    def test_duplicate_selection_and_base_skipped(self):
        self.branch("a", {"a.txt": "a"})
        self.assertEqual([b.name for b in self.scan("a", "a", "main").branches], ["a"])

    def test_select_worktree_by_path(self):
        a = self.worktree("a")
        r = self.scan(str(a))
        self.assertEqual([b.name for b in r.branches], ["a"])

    def test_detached_worktree(self):
        path = self.tmp / "experiment"
        self.git("worktree", "add", "-q", "--detach", str(path))
        self.write("new.txt", "x", cwd=path)
        r = self.scan()
        self.assertEqual(r.branches[0].name, "detached:experiment")
        self.assertEqual(r.branches[0].changes[0].path, "new.txt")
        self.assertEqual(self.scan("detached:experiment").branches[0].name, "detached:experiment")

    def test_unknown_branch(self):
        with self.assertRaisesRegex(RadarError, "unknown branch"):
            self.scan("does-not-exist")

    def test_unknown_base(self):
        with self.assertRaisesRegex(RadarError, "base revision"):
            self.scan(base="missing")

    def test_master_fallback(self):
        self.git("branch", "-m", "main", "master")
        self.assertEqual(self.scan().base.name, "master")

    def test_no_detectable_base(self):
        self.git("branch", "-m", "main", "trunk")
        with self.assertRaisesRegex(RadarError, "cannot determine"):
            self.scan()
        self.assertEqual(self.scan(base="trunk").base.name, "trunk")

    def test_run_from_subdirectory_and_linked_worktree(self):
        a = self.worktree("a")
        self.write("sub/file", "x", cwd=a)
        from worktree_radar import scan
        r, _ = scan(str(a / "sub"))
        self.assertEqual(r.base.name, "main")
        self.assertEqual([b.name for b in r.branches], ["a"])

    def test_missing_worktree_falls_back_to_commit(self):
        a = self.worktree("a")
        self.write("a.txt", "a", cwd=a)
        self.commit(cwd=a)
        shutil.rmtree(a)
        r = self.scan()
        self.assertEqual(len(r.branches), 1)
        self.assertEqual(r.branches[0].changes[0].path, "a.txt")
        self.assertTrue(any("missing or prunable" in n for n in r.notes))

    def test_ahead_behind(self):
        self.branch("a", {"a.txt": "a"})
        self.write("m.txt", "m")
        self.commit()
        b = self.scan("a").branches[0]
        self.assertEqual((b.ahead, b.behind), (1, 1))

    def test_not_a_repository(self):
        from worktree_radar import scan
        with self.assertRaises(RadarError):
            scan(str(self.tmp))
        with self.assertRaises(RadarError):
            scan(str(self.tmp / "absent"))


class SnapshotTests(RepoTest):
    def test_unstaged_staged_and_untracked(self):
        a = self.worktree("a")
        self.write("app.txt", self.lines(l1="changed\n"), cwd=a)
        self.write("staged.txt", "staged", cwd=a)
        self.write("untracked.txt", "untracked", cwd=a)
        self.write("secret.ignored", "ignored", cwd=a)
        self.git("add", "staged.txt", cwd=a)
        full = self.scan().branches[0]
        self.assertTrue(full.dirty)
        self.assertEqual({c.path for c in full.changes}, {"app.txt", "staged.txt", "untracked.txt"})
        tracked = self.scan(mode="tracked").branches[0]
        self.assertEqual({c.path for c in tracked.changes}, {"app.txt", "staged.txt"})
        committed = self.scan(mode="committed").branches[0]
        self.assertFalse(committed.dirty)
        self.assertEqual(committed.changes, [])

    def test_uncommitted_deletion(self):
        a = self.worktree("a")
        (a / "calc.py").unlink()
        c = self.scan().branches[0].changes
        self.assertEqual([(x.path, x.status) for x in c], [("calc.py", "D")])

    def test_working_tree_reverts_staged_change(self):
        a = self.worktree("a")
        original = (a / "calc.py").read_text()
        self.write("calc.py", "changed\n", cwd=a)
        self.git("add", "calc.py", cwd=a)
        self.write("calc.py", original, cwd=a)
        self.assertEqual(self.scan().branches[0].changes, [])

    def test_base_uncommitted_changes_are_included(self):
        self.branch("a", {"app.txt": self.lines(l1="branch\n")})
        self.write("app.txt", self.lines(l1="base dirty\n"))
        r = self.scan("a")
        self.assertTrue(r.base.dirty)
        self.assertIn("MERGE_CONFLICT", self.codes(r))
        self.assertNotIn("MERGE_CONFLICT", self.codes(self.scan("a", mode="committed")))

    def fingerprint(self):
        result = {}
        for base, dirs, files in os.walk(self.root):
            for name in files:
                p = Path(base) / name
                if p.is_file() and not p.is_symlink():
                    result[str(p.relative_to(self.root))] = hashlib.sha256(p.read_bytes()).hexdigest()
        return result

    def test_scan_does_not_modify_repository(self):
        a = self.worktree("a")
        b = self.worktree("b")
        self.write("app.txt", "a\n", cwd=a)
        self.write("app.txt", "b\n", cwd=b)
        before = self.fingerprint()
        index_before = self.git("status", "--porcelain", cwd=a)
        r = self.scan()
        self.assertIn("MERGE_CONFLICT", self.codes(r))
        self.assertEqual(before, self.fingerprint())
        self.assertEqual(index_before, self.git("status", "--porcelain", cwd=a))
        self.assertEqual((a / "app.txt").read_text(), "a\n")

    def test_nested_worktree_is_not_added_as_file(self):
        nested = self.root / ".trees" / "a"
        self.git("worktree", "add", "-q", "-b", "a", str(nested))
        self.write("a.txt", "a", cwd=nested)
        r = self.scan()
        self.assertFalse(r.base.dirty)
        self.assertEqual(r.branches[0].name, "a")

    def test_special_filenames(self):
        name = "dir with space/uni-é\tfile.txt" if os.name != "nt" else "dir with space/file.txt"
        self.branch("a", {name: "one\n"})
        self.branch("b", {name: "two\n"})
        r = self.scan("a", "b")
        self.assertEqual(self.find(r, "MERGE_CONFLICT")[0].paths, [name])
        status, out, _ = self.cli("a", "b")
        self.assertEqual(status, 1)
        self.assertNotIn("\tfile", out)

    def test_unresolved_index_is_reported(self):
        self.branch("a", {"app.txt": "a\n"})
        self.write("app.txt", "main\n")
        self.commit()
        self.branch("b", {"other.txt": "other"})
        self.git("merge", "a", check=False)
        r = self.scan("b")
        self.assertTrue(any("unresolved merge" in n for n in r.notes))

    def test_binary_conflict(self):
        self.write("image.bin", b"\0base")
        self.commit()
        self.branch("a", {"image.bin": b"\0aaa"})
        self.branch("b", {"image.bin": b"\0bbb"})
        self.assertIn("MERGE_CONFLICT", self.codes(self.scan("a", "b")))
