import contextlib
import io
import json
import os
from unittest import mock

from helpers import RepoTest
from worktree_radar import scan
from worktree_radar.report import render
from worktree_radar.watch import fingerprint, watch


class WatchTests(RepoTest):
    def setUp(self):
        super().setUp()
        self.feature = self.worktree("feature")

    def fp(self, **kwargs):
        return fingerprint(str(self.root), **kwargs)

    def changed(self, action, **kwargs):
        before = self.fp(**kwargs)
        action()
        self.assertNotEqual(before, self.fp(**kwargs))

    def test_detects_commits_and_worktree_membership(self):
        def commit():
            self.write("new.txt", "committed", cwd=self.feature)
            self.commit("feature change", cwd=self.feature)
        self.changed(commit)
        self.changed(lambda: self.worktree("second"))
        self.changed(lambda: self.git("worktree", "remove", str(self.feature)))

    def test_detects_repeated_edits_to_modified_files(self):
        self.changed(lambda: self.write("app.txt", "first", cwd=self.feature))
        self.changed(lambda: self.write("app.txt", "other", cwd=self.feature))
        self.changed(lambda: self.write("untracked.txt", "one", cwd=self.feature))
        self.changed(lambda: self.write("untracked.txt", "two", cwd=self.feature))
        self.changed(lambda: (self.feature / "untracked.txt").unlink())

    def test_modes_and_ignored_files(self):
        before = self.fp()
        self.write("build.ignored", "ignored", cwd=self.feature)
        self.assertEqual(before, self.fp())

        committed = self.fp(mode="committed")
        tracked = self.fp(mode="tracked")
        self.write("untracked.txt", "new", cwd=self.feature)
        self.assertEqual(tracked, self.fp(mode="tracked"))
        self.write("app.txt", "changed", cwd=self.feature)
        self.assertNotEqual(tracked, self.fp(mode="tracked"))
        self.assertEqual(committed, self.fp(mode="committed"))

    def test_staged_rename_and_symlink(self):
        self.changed(lambda: self.git("mv", "app.txt", "renamed file.txt", cwd=self.feature))
        link = self.feature / "link"
        self.changed(lambda: os.symlink("calc.py", str(link)))
        def repoint():
            link.unlink()
            os.symlink("data/config.json", str(link))
        self.changed(repoint)

    def test_configuration_changes(self):
        self.changed(lambda: self.configure({"fail_on": "warning"}), mode="committed")
        before = self.fp(mode="committed", no_config=True)
        self.configure({"fail_on": "never"})
        self.assertEqual(before, self.fp(mode="committed", no_config=True))
        custom = self.tmp / "custom.json"
        custom.write_text("{}", encoding="utf-8")
        self.changed(lambda: custom.write_text('{"fail_on":"info"}', encoding="utf-8"),
                     config_path=str(custom))

    def test_watch_rescans_only_after_changes_and_suppresses_same_report(self):
        scans = []
        emitted = []
        actions = [
            lambda: None,
            lambda: self.write("app.txt", "unrelated", cwd=self.feature),
        ]
        poll = {"n": 0}

        def sleep(_):
            poll["n"] += 1
            if poll["n"] > 30:
                raise KeyboardInterrupt()
            if actions:
                actions.pop(0)()

        def run():
            scans.append(1)
            return "same report", 0

        with contextlib.redirect_stderr(io.StringIO()):
            status = watch(str(self.root), run, lambda text, code: emitted.append(text),
                           interval=1, sleep=sleep)
        self.assertEqual(status, 0)
        self.assertEqual(len(scans), 2)
        self.assertEqual(emitted, ["same report"])

    def drive(self, actions, *args):
        queue = list(actions)

        def sleep(_):
            # Change state on successive sleeps; debounce may consume no-op entries.
            if queue:
                queue.pop(0)()
            else:
                raise KeyboardInterrupt()

        with mock.patch("worktree_radar.watch.time.sleep", side_effect=sleep):
            return self.cli("--watch", "--interval", "0.1", "--fail-on", "never", *args)

    def test_cli_json_stream(self):
        actions = [
            lambda: self.write("app.txt", "changed by feature", cwd=self.feature),
            lambda: None,
            lambda: None,
            lambda: None,
        ]
        code, out, err = self.drive(actions, "-f", "json", "--watch-count", "2")
        self.assertEqual(code, 0, err)
        reports = [json.loads(line) for line in out.splitlines()]
        self.assertEqual(len(reports), 2)
        self.assertEqual(reports[1]["schema_version"], 1)
        self.assertNotEqual(reports[0], reports[1])

    def test_output_inside_worktree_does_not_trigger_loop(self):
        output = self.feature / "radar-report.txt"
        polls = {"n": 0}
        emitted = []
        scans = []

        def run():
            scans.append(1)
            return f"report {len(scans)}", 0

        def emit(text, status):
            output.write_text(text, encoding="utf-8")
            emitted.append(text)

        def sleep(_):
            polls["n"] += 1
            if polls["n"] >= 3:
                raise KeyboardInterrupt()

        with contextlib.redirect_stderr(io.StringIO()):
            watch(str(self.root), run, emit, output=str(output), sleep=sleep)
        self.assertEqual(len(scans), 1)
        self.assertEqual(emitted, ["report 1"])

    def test_recovers_after_invalid_configuration(self):
        emissions = []
        self.configure({"fail_on": "error"})
        actions = [
            lambda: self.write(".worktree-radar.json", "invalid json"),
            lambda: self.configure({"fail_on": "warning"}),
        ]

        def run():
            report, _ = scan(str(self.root))
            return render(report, "json"), 0

        def sleep(seconds):
            if seconds < 1:
                return
            if actions:
                actions.pop(0)()
            else:
                raise KeyboardInterrupt()

        errors = io.StringIO()
        with contextlib.redirect_stderr(errors):
            watch(str(self.root), run, lambda text, status: emissions.append(text),
                  interval=1, every_scan=True, sleep=sleep)
        self.assertEqual(len(emissions), 2)
        self.assertIn("continuing to watch", errors.getvalue())

    def test_every_scan_and_exit_status(self):
        self.write("app.txt", self.lines(l1="main change"))
        self.write("app.txt", self.lines(l1="feature change"), cwd=self.feature)
        code, out, err = self.cli("--watch", "--watch-count", "1", "-f", "json")
        self.assertEqual(code, 1, err)
        self.assertTrue(json.loads(out)["findings"])

        code, out, err = self.drive(
            [lambda: self.write("untracked.txt", "a", cwd=self.feature),
             lambda: None, lambda: None, lambda: None],
            "-f", "json", "--watch-count", "2", "--watch-every-scan")
        self.assertEqual(code, 0, err)
        self.assertEqual(len(out.splitlines()), 2)

    def test_invalid_options(self):
        for args in [
            ("--interval", "1"),
            ("--watch-count", "2"),
            ("--watch-every-scan",),
            ("--watch", "--interval", "0"),
            ("--watch", "--interval", "nan"),
            ("--watch", "--interval", "inf"),
            ("--watch", "--watch-count", "-1"),
            ("--watch", "--list-codes"),
        ]:
            with self.subTest(args=args):
                self.assertEqual(self.cli(*args)[0], 2)

    def test_initial_error_stops(self):
        code, out, err = self.cli("--watch", "--base", "missing")
        self.assertEqual(code, 2)
        self.assertIn("base revision", err)
