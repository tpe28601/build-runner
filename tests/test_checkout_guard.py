"""Switching branches never drops local work that nobody agreed to drop."""

import contextlib
import errno
import io
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock
import warnings

from build_runner import checkout_guard, jobs, runner, workspaces
from build_runner.paths import ToolError, read_json, write_json
from build_runner.web_api import Api, HttpError


class RepoCase(unittest.TestCase):
    def setUp(self):
        warnings.simplefilter("ignore", ResourceWarning)
        temporary = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.git("init", "-q", "-b", "base")
        self.git("config", "core.autocrlf", "false")
        self.write("flags.txt", "clean")
        self.write("version.txt", "base")
        self.write(".gitignore", "ignored/\n*.log\n")
        self.commit("base")
        self.git("switch", "-qc", "target")
        self.write("version.txt", "target")
        self.write("config.ini", "from target")
        self.commit("target")
        self.git("switch", "-q", "base")

    def git(self, *args):
        run = subprocess.run(["git", "-C", str(self.repo), "-c", "user.name=Sample", "-c", "user.email=sample@example.invalid",
                              "-c", "commit.gpgsign=false", *args], capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(run.returncode, 0, run.stderr)
        return run.stdout.strip()

    def commit(self, message):
        self.git("add", "-A", "-f")
        self.git("commit", "-qm", message)

    def write(self, name, text):
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="")

    def read(self, name):
        return (self.repo / name).read_text(encoding="utf-8")

    def spec(self, target="target", force=False, approve=True, **extra):
        spec = {"target": target, "force": force, "submodule": False, **extra}
        if force and approve:
            spec["approved"] = checkout_guard.approval(self.repo, spec)
        return spec

    def switch(self, spec):
        runner.run_checkout(str(self.repo), spec, io.BytesIO())

    def refused(self, spec, code):
        with self.assertRaises(ToolError) as raised:
            self.switch(spec)
        self.assertEqual(raised.exception.code, code)
        return str(raised.exception)


class SwitchTests(RepoCase):
    def test_untracked_file_in_the_way_is_never_replaced(self):
        self.write("config.ini", "local only")
        self.write("stay.tmp", "unrelated")
        for target in ("target", self.git("rev-parse", "target")):
            for force in (False, True):
                with self.subTest(target=target, force=force):
                    self.assertIn("config.ini", self.refused(self.spec(target, force), "CHECKOUT_UNTRACKED_CONFLICT"))
                    self.assertEqual((self.read("config.ini"), self.read("stay.tmp")), ("local only", "unrelated"))
                    self.assertEqual(self.git("branch", "--show-current"), "base")
        (self.repo / "config.ini").unlink()
        self.switch(self.spec(force=True))
        self.assertEqual((self.read("config.ini"), self.read("stay.tmp")), ("from target", "unrelated"))

    def test_remote_branch_and_ignored_files_are_covered(self):
        self.git("switch", "-q", "target")
        self.write("ignored/key.bin", "tracked there")
        self.commit("force-added")
        self.git("update-ref", "refs/remotes/origin/target", "target")
        self.git("config", "remote.origin.url", str(self.root / "none"))
        self.git("config", "remote.origin.fetch", "+refs/heads/*:refs/remotes/origin/*")
        self.git("switch", "-q", "base")
        self.write("ignored/key.bin", "mine")
        for target in ("target", "refs/remotes/origin/target"):
            for force in (False, True):
                with self.subTest(target=target, force=force):
                    self.refused(self.spec(target, force), "CHECKOUT_UNTRACKED_CONFLICT")
                    self.assertEqual(self.read("ignored/key.bin"), "mine")

    def test_file_and_folder_in_each_others_place(self):
        self.git("switch", "-q", "target")
        self.write("tools/run.py", "x")
        self.write("notes", "x")
        self.commit("more")
        self.git("switch", "-q", "base")
        self.write("tools", "my file")
        self.write("notes/today.txt", "my notes")
        message = self.refused(self.spec(force=True), "CHECKOUT_UNTRACKED_CONFLICT")
        self.assertIn("tools", message)
        self.assertIn("notes", message)
        self.assertEqual((self.read("tools"), self.read("notes/today.txt")), ("my file", "my notes"))

    def test_moves_between_branches_are_not_conflicts(self):
        self.git("switch", "-q", "target")
        self.git("mv", "flags.txt", "tmp.txt")
        self.git("mv", "tmp.txt", "Flags.txt")
        self.git("rm", "-q", "version.txt")
        self.write("version.txt/a", "now a folder")
        self.commit("rename")
        self.git("switch", "-q", "base")
        for target in ("target", "base", "target"):
            self.switch(self.spec(target))
        self.assertEqual(self.read("version.txt/a"), "now a folder")

    def test_file_hidden_from_git_status_is_not_replaced(self):
        for flag in ("--assume-unchanged", "--skip-worktree"):
            for force in (False, True):
                with self.subTest(flag=flag, force=force):
                    self.git("update-index", flag, "version.txt")
                    self.write("version.txt", "my local version")
                    self.refused(self.spec(force=force), "CHECKOUT_UNTRACKED_CONFLICT")
                    self.assertEqual(self.read("version.txt"), "my local version")
                    self.git("update-index", flag.replace("--", "--no-"), "version.txt")
                    self.git("checkout", "--", "version.txt")

    def test_plain_switch_keeps_changes_that_do_not_conflict(self):
        self.write("flags.txt", "local flags")
        self.switch(self.spec())
        self.assertEqual((self.read("version.txt"), self.read("flags.txt")), ("target", "local flags"))
        self.assertIs(workspaces.source_state(self.repo)["dirty"], True)

    def test_force_drops_only_what_was_approved(self):
        self.write("flags.txt", "old edit")
        spec = self.spec(force=True)
        self.write("flags.txt", "newer edit")
        self.assertIn("flags.txt", self.refused(spec, "CHECKOUT_CONFIRM_REQUIRED"))
        self.assertEqual(self.read("flags.txt"), "newer edit")
        self.write("flags.txt", "old edit")
        self.git("add", "flags.txt")   # same bytes, but now staged
        self.refused(spec, "CHECKOUT_CONFIRM_REQUIRED")
        self.git("reset", "-q")
        self.switch(spec)
        self.assertEqual(self.read("flags.txt"), "clean")

    def test_staged_version_is_part_of_the_approval(self):
        self.write("flags.txt", "staged one")
        self.git("add", "flags.txt")
        self.write("flags.txt", "on disk")
        spec = self.spec(force=True)
        self.write("flags.txt", "staged two")
        self.git("add", "flags.txt")
        self.write("flags.txt", "on disk")
        self.refused(spec, "CHECKOUT_CONFIRM_REQUIRED")

    def test_plan_from_an_older_version_may_only_switch_a_clean_tree(self):
        self.write("flags.txt", "edit")
        self.refused(self.spec(force=True, approve=False), "CHECKOUT_CONFIRM_REQUIRED")
        self.git("checkout", "--", "flags.txt")
        self.switch(self.spec(force=True, approve=False))
        self.assertEqual(self.read("version.txt"), "target")

    def test_moved_target_and_unpushed_commits_need_a_new_approval(self):
        spec = self.spec(force=True)
        self.git("branch", "-f", "target", self.git("commit-tree", "-p", "target", "-m", "moved", "target^{tree}"))
        self.refused(spec, "CHECKOUT_CONFIRM_REQUIRED")
        self.git("update-ref", "refs/remotes/origin/target", "target~1")
        self.git("config", "remote.origin.url", str(self.root / "none"))
        self.git("config", "remote.origin.fetch", "+refs/heads/*:refs/remotes/origin/*")
        remote = self.spec("refs/remotes/origin/target", force=True)
        self.assertEqual(remote["approved"]["resets"], {"branch": "target", "commit": self.git("rev-parse", "target")})
        self.git("branch", "-f", "target", self.git("commit-tree", "-p", "target", "-m", "newer", "target^{tree}"))
        self.refused(remote, "CHECKOUT_CONFIRM_REQUIRED")

    def test_unreadable_state_stops_the_switch(self):
        self.write("flags.txt", "edit")
        spec = self.spec(force=True)
        real = workspaces.git

        def broken(path, *args, **kwargs):
            if "diff" in args or "diff-index" in args:
                if kwargs.get("required"):
                    raise ToolError("GIT_TIMEOUT", "timed out")
                return None
            return real(path, *args, **kwargs)
        with mock.patch.object(workspaces, "git", broken):
            for each in (spec, self.spec()):
                self.refused(each, "CHECKOUT_STATE_UNKNOWN")
        self.assertEqual(self.read("flags.txt"), "edit")

    def test_folder_standing_in_for_a_tracked_file_keeps_its_local_files(self):
        for early in (True, False):
            for name in ("late.txt", "kept.log"):   # the second one is ignored by Git
                with self.subTest(before_confirming=early, name=name):
                    (self.repo / "version.txt").unlink()
                    (self.repo / "version.txt").mkdir()
                    if early:
                        self.write(f"version.txt/{name}", "mine")
                    spec = self.spec(force=True)
                    self.write(f"version.txt/{name}", "mine")
                    self.refused(spec, "CHECKOUT_UNTRACKED_CONFLICT")
                    self.assertEqual(self.read(f"version.txt/{name}"), "mine")
                    shutil.rmtree(self.repo / "version.txt")
                    self.git("checkout", "--", "version.txt")

    def test_folder_in_place_of_a_file_both_versions_share(self):
        (self.repo / "flags.txt").unlink()
        self.write("flags.txt/local.txt", "mine")
        self.refused(self.spec(force=True), "CHECKOUT_UNTRACKED_CONFLICT")
        self.assertEqual(self.read("flags.txt/local.txt"), "mine")

    def test_file_in_place_of_a_tracked_folder(self):
        self.write("tool/run.py", "x")
        self.commit("tool")
        shutil.rmtree(self.repo / "tool")
        self.write("tool", "my file")
        self.refused(self.spec("base", force=True), "CHECKOUT_UNTRACKED_CONFLICT")
        self.assertEqual(self.read("tool"), "my file")

    def racing(self, action):
        """Run *action* at the last moment: right before Git itself starts to switch."""
        real, pending = workspaces.git, [action]

        def git(path, *args, **kwargs):
            if args[0] in ("switch", "checkout") and pending:
                pending.pop()()
            return real(path, *args, **kwargs)
        return mock.patch.object(workspaces, "git", git)

    def test_edit_at_the_last_moment_is_not_lost(self):
        self.git("switch", "-q", "target")
        self.write("ignored/key.bin", "tracked there")
        self.commit("key")
        self.git("switch", "-q", "base")
        for target in ("target", self.git("rev-parse", "target")):
            for approved in (False, True):
                for name in ("version.txt", "config.ini", "ignored/key.bin"):
                    with self.subTest(target=target, approved=approved, name=name):
                        if approved:
                            self.write("flags.txt", "drop this")
                        spec = self.spec(target, force=True)
                        with self.racing(lambda: self.write(name, "typed just now")), self.assertRaises(ToolError):
                            self.switch(spec)
                        self.assertEqual(self.read(name), "typed just now")
                        self.assertEqual(self.git("branch", "--show-current"), "base")
                        # A refused switch gives back what it had put aside.
                        self.assertEqual(self.read("flags.txt"), "drop this" if approved else "clean")
                        self.git("checkout", "--", ".")
                        self.git("clean", "-fdxq")

    def test_failed_switch_restores_staged_and_deleted_state(self):
        self.write("flags.txt", "staged")
        self.write("new.txt", "staged new file")
        self.git("add", "-A")
        self.write("flags.txt", "on disk")
        self.git("rm", "-q", "version.txt")
        before = self.git("status", "--porcelain"), self.git("diff", "--cached"), self.git("diff")
        with self.racing(lambda: self.write("config.ini", "typed just now")), self.assertRaises(ToolError):
            self.switch(self.spec(force=True))
        (self.repo / "config.ini").unlink()
        self.assertEqual((self.git("status", "--porcelain"), self.git("diff", "--cached"), self.git("diff")), before)

    def test_dropped_edits_of_every_kind_leave_a_clean_target(self):
        self.write("flags.txt", "edit")
        self.write("version.txt", "edit")
        self.write("new.txt", "staged new file")
        self.git("add", "new.txt", "flags.txt")
        self.write("flags.txt", "edit again")
        (self.repo / ".gitignore").unlink()
        self.switch(self.spec(force=True))
        self.assertEqual((self.git("status", "--porcelain"), self.read("version.txt"), self.read("flags.txt")),
                         ("", "target", "clean"))
        kept = [path.read_text() for path in (self.repo / ".git" / "build-runner-dropped").rglob("*") if path.name.isdigit()]
        self.assertIn("edit again", kept)

    def other_drive(self):
        """The worktree is on another drive than its Git folder: nothing can be renamed between them."""
        def apart(real):
            def move(source, target, *args, **kwargs):
                if (checkout_guard.DROPPED in str(source)) != (checkout_guard.DROPPED in str(target)):
                    raise OSError(errno.EXDEV, "different drive")
                return real(source, target, *args, **kwargs)
            return move
        stack = contextlib.ExitStack()
        for name in ("replace", "rename"):
            stack.enter_context(mock.patch.object(os, name, apart(getattr(os, name))))
        return stack

    def test_worktree_on_another_drive(self):
        self.write("flags.txt", "edit")
        with self.other_drive():
            self.switch(self.spec(force=True))
        self.assertEqual((self.git("status", "--porcelain"), self.read("version.txt"), self.read("flags.txt")),
                         ("", "target", "clean"))
        self.git("switch", "-q", "base")
        self.write("flags.txt", "edit")
        before = self.git("status", "--porcelain")
        with self.other_drive(), self.racing(lambda: self.write("version.txt", "typed just now")), self.assertRaises(ToolError):
            self.switch(self.spec(force=True))
        self.git("checkout", "-q", "--", "version.txt")
        self.assertEqual((self.git("status", "--porcelain"), self.read("flags.txt")), (before, "edit"))

    def workspace_switch(self, **extra):
        write_json(self.root / "data" / "workspaces.json", [{"id": "ws", "name": "Sample", "path": str(self.repo)}])
        api = Api(self.root / "data", {"version": "0"}, None)
        task = api.route("POST", "/api/workspaces/ws/git", {}, {"action": "checkout", "branch": "refs/heads/target",
                                                              "force": True, "confirm": True, **extra})[1]["result"]
        while api.git_tasks[task["id"]]["state"] == "running":
            threading.Event().wait(0.02)
        return api.git_tasks[task["id"]]

    def test_workspace_page_lists_the_edits_it_would_drop(self):
        self.write("flags.txt", "edit")
        asked = self.workspace_switch()
        self.assertEqual((asked["state"], asked["error"]["code"], asked["error"]["detail"]["changes"]),
                         ("failed", "CHECKOUT_CONFIRM_REQUIRED", ["flags.txt"]))
        token = asked["error"]["detail"]["token"]
        self.write("flags.txt", "newer edit")
        self.assertEqual(self.workspace_switch(checkoutToken=token)["error"]["code"], "CHECKOUT_CONFIRM_REQUIRED")
        self.assertEqual(self.read("flags.txt"), "newer edit")
        token = self.workspace_switch()["error"]["detail"]["token"]
        self.assertEqual(self.workspace_switch(checkoutToken=token)["state"], "success")
        self.assertEqual((self.read("flags.txt"), self.read("version.txt")), ("clean", "target"))

    def test_workspace_page_switch_has_the_same_protection(self):
        self.write("config.ini", "local only")
        api = Api(self.root / "data", {"version": "0"}, None)
        refs = ["refs/heads/base", "refs/heads/target"]
        for force in (False, True):
            with self.assertRaises(ToolError) as raised:
                api.mutate_git(str(self.repo), None, "checkout", "refs/heads/target", refs, force)
            self.assertEqual(raised.exception.code, "CHECKOUT_UNTRACKED_CONFLICT")
        self.assertEqual(self.read("config.ini"), "local only")


class SubmoduleTests(RepoCase):
    """base uses commit A of the submodule, target uses B, which tracks files that A ignores."""

    def setUp(self):
        super().setUp()
        for name, value in (("GIT_CONFIG_COUNT", "1"), ("GIT_CONFIG_KEY_0", "protocol.file.allow"), ("GIT_CONFIG_VALUE_0", "always")):
            patcher = mock.patch.dict(os.environ, {name: value})
            patcher.start()
            self.addCleanup(patcher.stop)
        self.a, self.b = {}, {}
        inner = self.make("inner")
        sub = self.make("sub", inner)
        self.git("switch", "-q", "base")
        self.git("submodule", "--quiet", "add", str(sub), "sub")
        self.point("A")
        self.commit("sub A")
        self.git("switch", "-q", "target")
        self.git("clean", "-ffdxq")
        self.git("submodule", "--quiet", "add", "--force", str(sub), "sub")
        self.point("B")
        self.commit("sub B")
        self.git("switch", "-q", "base")
        self.git("submodule", "--quiet", "update", "--init", "--recursive")

    def make(self, name, inner=None):
        folder = self.root / name
        folder.mkdir()
        run = lambda *args: self.at(folder, *args)
        run("init", "-q", "-b", "main")
        run("config", "core.autocrlf", "false")
        (folder / ".gitignore").write_text("*.local\n")
        if inner:
            run("submodule", "--quiet", "add", str(inner), "inner")
            run("-C", "inner", "checkout", "-q", self.a["inner"])
        run("add", "-A")
        run("commit", "-qm", "A")
        self.a[name] = run("rev-parse", "HEAD")
        (folder / "test.local").write_text("from B")
        run("add", "-f", "test.local")
        if inner:
            run("-C", "inner", "checkout", "-q", self.b["inner"])
            run("add", "inner")
        run("commit", "-qm", "B")
        self.b[name] = run("rev-parse", "HEAD")
        return folder

    def at(self, folder, *args):
        run = subprocess.run(["git", "-C", str(folder), "-c", "user.name=Sample", "-c", "user.email=sample@example.invalid",
                              "-c", "commit.gpgsign=false", *args], capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(run.returncode, 0, run.stderr)
        return run.stdout.strip()

    def point(self, version):
        self.at(self.repo / "sub", "checkout", "-q", (self.a if version == "A" else self.b)["sub"])

    def head(self, name="sub"):
        return self.at(self.repo / name, "rev-parse", "HEAD")

    def test_update_moves_submodules_when_nothing_is_in_the_way(self):
        self.switch(self.spec(force=True, submodule=True))
        self.assertEqual((self.head(), self.head("sub/inner")), (self.b["sub"], self.b["inner"]))

    def test_local_files_inside_submodules_are_kept(self):
        for name in ("sub/test.local", "sub/inner/test.local"):
            for force in (False, True):
                with self.subTest(name=name, force=force):
                    self.write(name, "mine")
                    self.assertIn(name, self.refused(self.spec(force=force, submodule=True), "CHECKOUT_UNTRACKED_CONFLICT"))
                    self.assertEqual((self.read(name), self.git("branch", "--show-current"), self.head()),
                                     ("mine", "base", self.a["sub"]))
                    (self.repo / name).unlink()
        self.write("sub/test.local", "mine")
        self.switch(self.spec(submodule=False))   # the submodule itself is left alone
        self.assertEqual(self.read("sub/test.local"), "mine")

    def test_commit_that_must_be_fetched_first_is_checked_too(self):
        source = self.root / "sub"
        self.at(source, "rm", "-q", "--cached", "test.local")
        (source / "late.local").write_text("from C")
        self.at(source, "add", "-f", "late.local")
        self.at(source, "commit", "-qm", "C")
        newest = self.at(source, "rev-parse", "HEAD")
        self.git("switch", "-qc", "later")
        self.git("update-index", "--cacheinfo", f"160000,{newest},sub")
        self.git("commit", "-qm", "sub C")
        self.git("switch", "-q", "base")
        self.write("sub/late.local", "mine")
        self.refused(self.spec("later", submodule=True), "CHECKOUT_UNTRACKED_CONFLICT")
        self.assertEqual(self.read("sub/late.local"), "mine")
        (self.repo / "sub" / "late.local").unlink()
        self.switch(self.spec("later", submodule=True))
        self.assertEqual(self.head(), newest)

    def test_uninitialised_submodule_folder_with_files(self):
        self.git("submodule", "--quiet", "deinit", "-f", "sub")
        self.switch(self.spec(submodule=True))   # empty folder: nothing to protect
        self.git("submodule", "--quiet", "deinit", "-f", "sub")
        self.write("sub/notes.txt", "mine")
        self.refused(self.spec("base", submodule=True), "CHECKOUT_UNTRACKED_CONFLICT")
        self.assertEqual(self.read("sub/notes.txt"), "mine")

    def test_staged_submodule_version_needs_approval(self):
        self.point("B")
        self.git("add", "sub")
        self.assertEqual(list(self.spec(force=True)["approved"]["changes"]), ["sub"])
        self.refused(self.spec(force=True, approve=False), "CHECKOUT_CONFIRM_REQUIRED")
        self.assertIn(self.b["sub"], self.git("ls-files", "-s", "sub"))
        self.switch(self.spec(force=True, submodule=True))
        self.assertEqual(self.git("status", "--porcelain"), "")

    def test_recursive_setting_does_not_bypass_the_check(self):
        self.git("config", "submodule.recurse", "true")
        self.write("sub/test.local", "mine")
        self.refused(self.spec(submodule=False), "CHECKOUT_UNTRACKED_CONFLICT")
        self.assertEqual(self.read("sub/test.local"), "mine")

    def test_workspace_page_submodule_update_keeps_local_files(self):
        self.git("switch", "-q", "target")
        self.write("sub/test.local", "mine")
        api = Api(self.root / "data", {"version": "0"}, None)
        with self.assertRaises(ToolError) as raised:
            api.mutate_git(str(self.repo), None, "submodule", None, [])
        self.assertEqual((raised.exception.code, self.read("sub/test.local")), ("CHECKOUT_UNTRACKED_CONFLICT", "mine"))


@unittest.skipUnless(os.name == "nt", "Runs real Windows jobs")
class RestartTests(RepoCase):
    def setUp(self):
        super().setUp()
        self.data = self.root / "data"
        write_json(self.data / "workspaces.json", [{"id": "ws", "name": "Sample", "path": str(self.repo)}])
        self.api = Api(self.data, {"version": "0"}, None)
        self.recipe("raise SystemExit(1)")

    def recipe(self, code):
        write_json(self.data / "recipes" / "sample.json", {"name": "sample", "steps": [{"argv": [sys.executable, "-c", code]}]})

    def post(self, path, **body):
        return self.api.route("POST", path, {}, body)[1]

    def submit(self, check=False, **extra):
        return self.post("/api/jobs/check" if check else "/api/jobs", workspaceIds=["ws"], recipe="sample", **extra)

    def done(self, row):
        return jobs.wait(self.data, row["id"])

    def test_restart_asks_again_before_dropping_new_edits(self):
        failed = self.done(self.submit(checkout={"target": "target", "force": True, "submodule": False})["result"][0])
        self.assertEqual(failed["state"], "failed")
        self.write("flags.txt", "new edits after failure")
        path = f"/api/jobs/{failed['id']}/restart"
        with self.assertRaises(HttpError) as raised:
            self.post(path, confirm=True)
        error = raised.exception.response["error"]
        self.assertEqual((raised.exception.status, error["code"], error["detail"]["changes"]),
                         (409, "CHECKOUT_CONFIRM_REQUIRED", ["flags.txt"]))
        self.assertEqual(self.read("flags.txt"), "new edits after failure")
        self.assertNotIn("restartedAs", jobs.get_job(self.data, failed["id"]))
        # A confirmation is for the files as they were shown, not for later edits.
        self.write("flags.txt", "even newer")
        with self.assertRaises(HttpError) as raised:
            self.post(path, confirm=True, checkoutToken=error["detail"]["token"])
        token = raised.exception.response["error"]["detail"]["token"]
        self.done(self.post(path, confirm=True, checkoutToken=token)["result"])
        self.assertEqual(self.read("flags.txt"), "clean")

    def test_declined_restart_leaves_the_running_job_alone(self):
        gate = self.root / "gate"
        self.recipe(f"import os,time\nwhile not os.path.exists(r'{gate}'): time.sleep(.05)")
        running = self.submit(checkout={"target": "target", "force": True, "submodule": False})["result"][0]
        while jobs.get_job(self.data, running["id"])["step"] != "Step 1":
            threading.Event().wait(0.05)
        self.write("flags.txt", "edit during the build")
        with self.assertRaises(HttpError):
            self.post(f"/api/jobs/{running['id']}/restart", confirm=True)
        self.assertEqual(jobs.get_job(self.data, running["id"])["state"], "running")
        # An edit made while the next forced job waits is kept too.
        spec = {"target": "base", "force": True, "submodule": False}
        waiting = self.submit(checkout=spec, checkoutToken=self.submit(check=True, checkout=spec)["checkoutToken"])["result"][0]
        self.write("flags.txt", "edit while queued")
        gate.touch()
        self.assertEqual(self.done(running)["state"], "success")
        stopped = self.done(waiting)
        self.assertEqual((stopped["state"], self.read("flags.txt")), ("failed", "edit while queued"))
        self.assertIn("flags.txt", stopped["message"])

    def test_preview_shows_what_would_be_dropped_and_binds_it(self):
        self.write("flags.txt", "edit")
        self.write("config.ini", "local only")
        spec = {"target": "target", "force": True, "submodule": False}
        check = self.submit(check=True, checkout=spec)
        found = {warning["code"]: warning for warning in check["warnings"]}
        self.assertEqual(found["CHECKOUT_DISCARDS"]["files"], ["flags.txt"])
        self.assertEqual(found["CHECKOUT_UNTRACKED"]["files"], ["config.ini"])
        (self.repo / "config.ini").unlink()
        token = self.submit(check=True, checkout=spec)["checkoutToken"]
        self.write("flags.txt", "edit after preview")
        with self.assertRaises(HttpError) as raised:
            self.submit(checkout=spec, checkoutToken=token)
        self.assertEqual(raised.exception.response["error"]["code"], "CHECKOUT_CONFIRM_REQUIRED")
        self.assertEqual(jobs.list_jobs(self.data), [])
        plain = self.submit(check=True, checkout={"target": "target", "submodule": False})
        self.assertEqual(plain["warnings"], [])

    def test_forced_submission_without_a_confirmation_is_refused(self):
        spec = {"target": "target", "force": True, "submodule": False}
        self.write("flags.txt", "edit")
        with self.assertRaises(HttpError) as raised:
            self.submit(checkout=spec)
        error = raised.exception.response["error"]
        self.assertEqual((raised.exception.status, error["code"], error["detail"]["changes"]),
                         (409, "CHECKOUT_CONFIRM_REQUIRED", ["flags.txt"]))
        self.assertEqual((jobs.list_jobs(self.data), self.read("flags.txt")), ([], "edit"))
        self.done(self.submit(checkout=spec, checkoutToken=error["detail"]["token"])["result"][0])
        self.assertEqual(self.read("flags.txt"), "clean")
        self.done(self.submit(checkout={**spec, "target": "base"})["result"][0])   # nothing to drop: no question

    def test_job_records_whether_the_tree_had_changes(self):
        self.recipe("print('ok')")
        self.assertIs(self.done(self.submit()["result"][0])["dirty"], False)
        self.write("flags.txt", "local flags")
        row = self.done(self.submit(checkout={"target": "target", "submodule": False})["result"][0])
        self.assertEqual((row["state"], row["dirty"]), ("success", True))
        with mock.patch.object(workspaces, "git", return_value=None):
            self.assertIsNone(workspaces.source_state(self.repo)["dirty"])


if __name__ == "__main__":
    unittest.main()
