"""Which jobs may run at the same time, and in which order."""

from contextlib import contextmanager
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest import mock
import warnings

from build_runner import jobs, workspaces
from build_runner.paths import write_json


class DispatchTests(unittest.TestCase):
    """Real dispatcher, pretend runners: only the launch itself is replaced."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.data = Path(temporary.name).resolve()
        self.launched, self.dead = [], set()
        self.count = 0

        def popen(command, **_):
            self.launched.append(command[3])
            return mock.Mock(pid=len(self.launched))

        @contextmanager
        def token(pid, wait_ms=0):
            yield None if pid in self.dead else 7
        for name, value in (("subprocess", SimpleNamespace(**{**vars(subprocess), "Popen": popen})), ("process_token", token)):
            patcher = mock.patch.object(jobs, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def limit(self, value):
        write_json(self.data / "settings.json", {"maxConcurrentJobs": value})

    def queue(self, folder, repo="repo", checkout=None, **extra):
        self.count += 1
        row = {"id": f"{self.count:032x}", "workspace": folder, "workspaceId": folder, "workspacePath": str(self.data / folder),
               "recipe": "sample", "state": "queued", "queuedAt": f"2026-12-24T00:00:00.{self.count:03}+00:00",
               "startedAt": None, "exitCode": None, "pid": None, "argv": [], "checkoutTarget": checkout,
               "gitCommonDir": repo and str(self.data / repo / ".git"), **extra}
        jobs.save(self.data, row)
        jobs.dispatch(self.data)
        return row["id"]

    def states(self, *ids):
        return [jobs.get_job(self.data, job_id)["state"] for job_id in ids]

    def finish(self, job_id, state="success"):
        jobs.finish(self.data, jobs.get_job(self.data, job_id), state, 0)
        jobs.dispatch(self.data)

    def test_switching_and_building_in_one_repo_never_overlap(self):
        for limit in (2, 0):
            for first, second in ((None, "target"), ("target", None), ("target", "base")):
                with self.subTest(limit=limit, first=first, second=second):
                    self.limit(limit)
                    a, b = self.queue("Pkg1", checkout=first), self.queue("Pkg2", checkout=second)
                    self.assertEqual(self.states(a, b), ["running", "queued"])
                    self.finish(a)
                    self.assertEqual(self.states(a, b), ["success", "running"])
                    self.finish(b)
                    self.assertEqual((self.launched.count(a), self.launched.count(b)), (1, 1))

    def test_independent_builds_still_run_together(self):
        self.limit(0)
        rows = [self.queue("Pkg1"), self.queue("Pkg2"), self.queue("Other", repo="other", checkout="x"),
                self.queue("Third", repo="third", checkout="x"), self.queue("Plain", repo=None, gitUnknown=False)]
        self.assertEqual(self.states(*rows), ["running"] * 5)

    def test_switch_waits_for_a_submodule_of_the_same_repo(self):
        self.limit(0)
        rows = [self.queue("Pkg1", checkout="target"), self.queue("Sub", repo="repo/.git/modules/sub")]
        # The submodule's Git folder is inside the parent's.
        row = jobs.get_job(self.data, rows[1])
        self.assertTrue(row["gitCommonDir"].startswith(str(self.data / "repo" / ".git")))
        self.assertEqual(self.states(*rows), ["running", "queued"])

    def test_switch_and_a_job_whose_repo_is_unknown_do_not_overlap(self):
        self.limit(0)
        for extra in ({"gitUnknown": True}, {}):   # {}: written by an earlier version
            for first, second in ((dict(checkout="x"), dict(repo=None, **extra)), (dict(repo=None, **extra), dict(checkout="x")),
                                  (dict(repo=None, checkout="x", **extra), dict())):
                with self.subTest(first=first, second=second):
                    rows = [self.queue("One", **first), self.queue("Two", **second)]
                    self.assertEqual(self.states(*rows), ["running", "queued"])
                    before, row = (jobs.get_job(self.data, job_id) for job_id in rows)
                    codes = [warning["code"] for warning in jobs.check_conflicts(self.data, row, rows=[before])]
                    self.assertEqual(codes, ["QUEUE_REPO_UNKNOWN"])
                    self.finish(rows[0])
                    self.assertEqual(self.states(rows[1]), ["running"])   # never held for good
                    self.finish(rows[1])
        # Without a switch nothing has to wait.
        self.assertEqual(self.states(self.queue("One", repo=None, gitUnknown=True), self.queue("Two")), ["running"] * 2)

    def test_similar_repo_names_are_not_the_same_repo(self):
        self.limit(0)
        self.assertEqual(self.states(self.queue("A", repo="repo", checkout="x"), self.queue("B", repo="repo2")), ["running"] * 2)

    def test_waiting_switch_is_not_overtaken(self):
        self.limit(0)
        plain = self.queue("Pkg1")
        switch = self.queue("Pkg2", checkout="target")
        later = self.queue("Pkg3")                 # would keep the switch waiting for ever
        same = self.queue("Pkg2")                  # same folder: first in, first out
        other = self.queue("Other", repo="other")
        self.assertEqual(self.states(plain, switch, later, same, other), ["running", "queued", "queued", "queued", "running"])
        self.finish(plain)
        self.assertEqual(self.states(switch, later, same), ["running", "queued", "queued"])
        self.finish(switch)
        self.assertEqual(self.states(later, same), ["running", "running"])

    def test_failed_stopped_and_dead_jobs_release_the_repo(self):
        self.limit(2)
        for ending in ("failed", "stopped", "dead"):
            with self.subTest(ending=ending):
                a, b = self.queue("Pkg1", checkout="target"), self.queue("Pkg2")
                self.assertEqual(self.states(a, b), ["running", "queued"])
                if ending == "dead":
                    self.dead.add(jobs.get_job(self.data, a)["pid"])
                    jobs.dispatch(self.data)
                    jobs.dispatch(self.data)
                else:
                    self.finish(a, ending)
                self.assertEqual(self.states(b), ["running"])
                self.finish(b)
                self.assertEqual(self.launched.count(b), 1)

    def test_preview_says_the_same_as_the_dispatcher(self):
        self.limit(0)
        self.queue("Pkg1", checkout="target")

        def codes(folder, repo="repo", checkout=None):
            row = {"workspacePath": str(self.data / folder), "checkoutTarget": checkout,
                   "gitCommonDir": str(self.data / repo / ".git")}
            return [warning["code"] for warning in jobs.check_conflicts(self.data, row)]
        self.assertEqual(codes("Pkg2"), ["QUEUE_SHARED_CHECKOUT"])
        self.assertEqual(codes("Pkg1"), ["QUEUE_SAME_WORKSPACE"])
        self.assertEqual(codes("Pkg2", repo="other"), [])
        self.finish(f"{1:032x}")
        self.queue("Pkg1")
        self.assertEqual(codes("Pkg2"), ["SHARED_GIT_DIR"])
        self.assertEqual(codes("Pkg2", checkout="x"), ["QUEUE_SHARED_CHECKOUT"])


@unittest.skipUnless(os.name == "nt", "Runs real Windows jobs")
class SharedTreeTests(unittest.TestCase):
    def test_a_build_reads_one_version_while_a_sibling_switches(self):
        warnings.simplefilter("ignore", ResourceWarning)
        temporary = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name).resolve()
        repo, data = root / "repo", root / "data"

        def git(*args):
            subprocess.run(["git", "-C", str(repo), "-c", "user.name=Sample", "-c", "user.email=sample@example.invalid",
                            "-c", "commit.gpgsign=false", *args], check=True, capture_output=True)
        for name in ("Pkg1", "Pkg2"):
            (repo / name).mkdir(parents=True)
            (repo / name / "version.txt").write_text("base")
        git("init", "-q", "-b", "base")
        git("add", "-A")
        git("commit", "-qm", "base")
        git("switch", "-qc", "target")
        for name in ("Pkg1", "Pkg2"):
            (repo / name / "version.txt").write_text("target")
        git("commit", "-qam", "target")
        git("switch", "-q", "base")
        places = [{"id": name, "name": name, "path": str(repo / name)} for name in ("Pkg1", "Pkg2")]
        write_json(data / "settings.json", {"maxConcurrentJobs": 2})
        reading, release = root / "reading", root / "release"
        wait = "import os,time\ndef until(p):\n while not os.path.exists(p): time.sleep(.02)\n"
        write_json(data / "recipes" / "read.json", {"name": "read", "steps": [{"argv": [sys.executable, "-c",
            wait + f"print('ENTRY', open('version.txt').read(), flush=True)\nopen(r'{reading}','w').close()\n"
                   f"until(r'{release}')\nprint('EXIT', open('version.txt').read())"]}]})
        write_json(data / "recipes" / "quick.json", {"name": "quick", "steps": [{"argv": [sys.executable, "-c", "print('ok')"]}]})
        target = [{"target": "target", "submodule": False}]

        def start(place, recipe, checkouts=None):
            return jobs.start_many(data, [place], recipe, checkouts=checkouts)[0][0]["id"]

        def seen(job_id):
            text = (jobs.job_dir(data, job_id) / "build.log").read_text(encoding="utf-8")
            return [line.split()[1] for line in text.splitlines() if line.startswith(("ENTRY ", "EXIT "))]

        # A build is reading: the sibling's switch waits until it is done.
        reader = start(places[1], "read")
        deadline = time.monotonic() + 20
        while not reading.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        switcher = start(places[0], "quick", target)
        self.assertEqual(jobs.get_job(data, switcher)["state"], "queued")
        release.touch()
        self.assertEqual([jobs.wait(data, each)["state"] for each in (reader, switcher)], ["success", "success"])
        self.assertEqual(seen(reader), ["base", "base"])

        # Git did not answer in time which repository a folder belongs to: ask again, or wait.
        real = workspaces.git

        def slow(times):
            def ask(path, *args, **options):
                if "--git-common-dir" in args and times:
                    times.pop()
                    return None
                return real(path, *args, **options)
            return mock.patch.object(workspaces, "git", ask)
        for failures, unknown in ((1, False), (9, True)):
            with self.subTest(failures=failures), slow([1] * failures):
                state = workspaces.git_state(repo / "Pkg1", include_dirty=False, patient=True)
                self.assertEqual((state["gitUnknown"], bool(state["gitCommonDir"])), (unknown, not unknown))
        self.assertIs(workspaces.git_state(root, include_dirty=False)["gitUnknown"], False)   # simply not a repository
        git("switch", "-q", "base")
        reading.unlink()
        release.unlink()
        with slow([1] * 9):
            reader = start(places[1], "read")
        deadline = time.monotonic() + 20
        while not reading.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertIs(jobs.get_job(data, reader)["gitUnknown"], False)   # the runner found out
        with slow([1] * 9):
            switcher = start(places[0], "quick", target)
        self.assertEqual((jobs.get_job(data, switcher)["state"], jobs.get_job(data, switcher)["gitUnknown"]), ("queued", True))
        release.touch()
        self.assertEqual([jobs.wait(data, each)["state"] for each in (reader, switcher)], ["success", "success"])
        self.assertEqual(seen(reader), ["base", "base"])

        # A switch goes first: the build waits and then reads only the new version.
        git("switch", "-q", "base")
        switcher = start(places[0], "quick", target)
        reader = start(places[1], "read")
        rows = [jobs.wait(data, each) for each in (switcher, reader)]
        self.assertEqual([row["state"] for row in rows], ["success", "success"])
        self.assertGreaterEqual(rows[1]["startedAt"], rows[0]["endedAt"])
        self.assertEqual(seen(reader), ["target", "target"])


if __name__ == "__main__":
    unittest.main()
