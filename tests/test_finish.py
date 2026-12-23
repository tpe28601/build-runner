"""One build gets one history row, even when its status file cannot be saved."""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import tempfile
import time
import unittest
from unittest import mock

from build_runner import cli, history, jobs, workspaces
from build_runner.paths import ToolError
from build_runner.web_api import Api, HttpError


class FinishTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.data = Path(temporary.name)
        self.row = {"id": "a" * 32, "state": "running", "pid": 0, "pidToken": 1, "workspace": "sample",
                    "queuedAt": jobs.now(), "startedAt": jobs.now(), "endedAt": None, "exitCode": None,
                    "artifacts": ["out.bin"]}
        jobs.save(self.data, self.row)
        retry = mock.patch.object(jobs, "HISTORY_WAIT_SEC", 0, create=True)
        retry.start()
        self.addCleanup(retry.stop)

    @contextmanager
    def unreadable_history(self):
        """Opening a folder as a file fails the way a locked history does."""
        path, aside = self.data / "history.jsonl", self.data / "aside.jsonl"
        if path.exists():
            path.rename(aside)
        path.mkdir()
        try:
            yield
        finally:
            path.rmdir()
            if aside.exists():
                aside.rename(path)

    def results(self):
        return [(row["id"], row["state"], row["exitCode"]) for row in history.list_history(self.data)]

    def saved(self):
        return jobs.get_job(self.data, self.row["id"])

    def dead(self):
        token = mock.MagicMock()
        token.return_value.__enter__.return_value = None
        return mock.patch.object(jobs, "process_token", token)

    def recover(self):
        with self.dead():
            jobs.recover_dead(self.data, jobs.list_jobs(self.data))

    def fail_save(self, state, code, **extra):
        with mock.patch.object(jobs, "save", side_effect=PermissionError("locked")):
            with self.assertRaises(PermissionError):
                jobs.finish(self.data, dict(self.row), state, code, **extra)

    def test_failed_save_keeps_the_real_result(self):
        self.fail_save("success", 0)
        self.assertEqual(jobs.get_job(self.data, self.row["id"])["state"], "running")
        self.recover()
        rows = history.list_history(self.data)
        self.assertEqual([(row["id"], row["state"], row["exitCode"]) for row in rows], [(self.row["id"], "success", 0)])
        saved = jobs.get_job(self.data, self.row["id"])
        self.assertEqual((saved["state"], saved["exitCode"], saved["endedAt"]), ("success", 0, rows[0]["endedAt"]))
        self.assertEqual(saved["artifacts"], ["out.bin"])
        self.assertNotIn("message", saved)
        self.assertNotIn("logPath", saved)

    def test_repeated_failures_do_not_add_rows(self):
        self.fail_save("failed", 3, message="compile error")
        self.fail_save("failed", 1, message="Runner exited before recording a result.")
        self.recover()
        rows = history.list_history(self.data)
        self.assertEqual([(row["exitCode"], row["message"]) for row in rows], [(3, "compile error")])

    def test_dead_runner_without_a_result_is_failed_once(self):
        self.recover()
        self.recover()
        rows = history.list_history(self.data)
        self.assertEqual([row["state"] for row in rows], ["failed"])
        self.assertEqual(jobs.get_job(self.data, self.row["id"])["message"],
                         "Runner exited before recording a result.")

    def test_damaged_history_does_not_block_finishing(self):
        (self.data / "history.jsonl").write_text("not json\n", encoding="utf-8")
        jobs.finish(self.data, self.row, "success", 0)
        self.assertEqual(jobs.get_job(self.data, self.row["id"])["state"], "success")
        self.assertIn(self.row["id"], (self.data / "history.jsonl").read_text(encoding="utf-8"))

    def test_unreadable_history_does_not_hide_the_recorded_result(self):
        self.fail_save("success", 0)
        with self.unreadable_history():
            self.recover()
            self.assertNotIn(self.saved()["state"], jobs.ACTIVE)
            self.recover()
        self.recover()
        self.recover()
        self.assertEqual(self.results(), [(self.row["id"], "success", 0)])
        saved = self.saved()
        self.assertEqual((saved["state"], saved["exitCode"]), ("success", 0))
        for key in ("message", "historyError", "historyPending", "logPath"):
            self.assertNotIn(key, saved)

    def test_page_refresh_settles_the_result_without_running_jobs(self):
        self.fail_save("success", 0)
        with self.unreadable_history(), self.dead():
            jobs.reconcile(self.data)
            jobs.reconcile(self.data)
        rows = jobs.reconcile(self.data)
        self.assertEqual([row["state"] for row in rows], ["success"])
        self.assertEqual(self.results(), [(self.row["id"], "success", 0)])

    def test_unrecorded_failure_is_added_once_history_is_readable(self):
        with self.unreadable_history():
            self.recover()
            self.assertTrue(self.saved()["historyError"])
        self.recover()
        self.recover()
        self.assertEqual(self.results(), [(self.row["id"], "failed", 1)])
        self.assertNotIn("historyError", self.saved())

    def test_live_result_waits_for_history_and_keeps_its_details(self):
        with self.unreadable_history():
            jobs.finish(self.data, self.row, "failed", 3, report={"rootError": {"line": 7}})
        self.assertEqual(self.saved()["state"], "failed")
        self.recover()
        row, = history.list_history(self.data)
        self.assertEqual((row["exitCode"], row["rootError"], row["artifacts"]), (3, {"line": 7}, ["out.bin"]))
        self.assertGreaterEqual(row["durationSec"], 0)
        self.assertTrue(row["logPath"].endswith("build.log"))
        self.assertNotIn("historyError", row)
        self.assertNotIn("historyPending", row)

    def test_short_read_failure_is_retried(self):
        self.fail_save("success", 0)
        find, calls = history.find, []

        def flaky(*args):
            calls.append(args)
            if len(calls) < 3:
                raise PermissionError("locked")
            return find(*args)

        with mock.patch.object(jobs, "HISTORY_WAIT_SEC", 5), mock.patch.object(history, "find", flaky):
            self.recover()
        self.assertEqual(self.saved()["state"], "success")
        self.assertEqual(len(calls), 3)

    def test_damaged_line_does_not_hide_the_recorded_result(self):
        self.fail_save("success", 0)
        path = self.data / "history.jsonl"
        path.write_bytes(b'not json\n[]\n\xff\n' + path.read_bytes())
        self.recover()
        self.assertEqual(self.saved()["state"], "success")
        rows = [line for line in path.read_bytes().splitlines() if self.row["id"].encode() in line]
        self.assertEqual([json.loads(line)["state"] for line in rows], ["success"])

    def test_row_with_a_wrong_id_does_not_stop_the_queue(self):
        for bad in (b'{"id": []}', b'{"id": {}}', b'{"id": 5}', b'5', b'null'):
            for rules in ({}, {"count": 1}):
                with self.subTest(bad=bad, rules=rules):
                    path = self.data / "history.jsonl"
                    path.write_bytes(bad + b"\n")
                    (self.data / "settings.json").write_text(json.dumps({"historyRetention": rules}), encoding="utf-8")
                    jobs.save(self.data, self.row)
                    with self.dead():
                        jobs.reconcile(self.data)
                    self.assertEqual(self.saved()["state"], "failed")
                    self.assertEqual(path.read_bytes().count(self.row["id"].encode() + b'"'), 1)
                    self.assertTrue(path.read_bytes().startswith(bad))
                    with self.assertRaises(ToolError):
                        history.list_history(self.data)

    def test_waiting_result_settles_next_to_a_row_with_a_wrong_id(self):
        self.fail_save("success", 0)
        path = self.data / "history.jsonl"
        path.write_bytes(b'{"id": []}\n' + path.read_bytes())
        with self.unreadable_history():
            self.recover()
        self.recover()
        self.assertEqual(self.saved()["state"], "success")

    def test_restart_link_survives_settling(self):
        self.fail_save("success", 0)
        with self.unreadable_history():
            self.recover()
        jobs.save(self.data, {**self.saved(), "restartedAs": "b" * 32})
        self.recover()
        self.assertEqual((self.saved()["state"], self.saved()["restartedAs"]), ("success", "b" * 32))

    def test_queue_moves_on_while_history_is_unreadable(self):
        self.row.update(workspacePath=str(self.data / "one"))
        jobs.save(self.data, self.row)
        following = {**self.row, "id": "c" * 32, "state": "queued", "startedAt": None, "queuedAt": jobs.now()}
        jobs.save(self.data, following)
        token = mock.MagicMock()
        token.return_value.__enter__.side_effect = [None, 42]
        with self.unreadable_history(), mock.patch.object(jobs, "process_token", token), \
                mock.patch.object(jobs.subprocess, "Popen", return_value=mock.Mock(pid=99)):
            jobs.dispatch(self.data)
        self.assertEqual(jobs.get_job(self.data, following["id"])["state"], "running")
        self.assertNotIn(self.saved()["state"], jobs.ACTIVE)

    def test_waiting_result_is_not_swept_as_an_orphan(self):
        with self.unreadable_history():
            jobs.finish(self.data, self.row, "success", 0)
        old = time.time() - 48 * 3600
        for path in jobs.job_dir(self.data, self.row["id"]).iterdir():
            os.utime(path, (old, old))
        self.assertEqual(jobs.sweep_orphans(self.data), [])
        self.recover()
        self.assertEqual(self.results(), [(self.row["id"], "success", 0)])

    def late_result(self, count):
        """A ends first, but history takes its row only after the one of B."""
        (self.data / "settings.json").write_text(json.dumps({"historyRetention": {"count": count}}), encoding="utf-8")
        first = {**self.row, "workspaceId": "lab"}
        second = {**first, "id": "b" * 32}
        for row in (first, second):
            jobs.save(self.data, row)
            (jobs.job_dir(self.data, row["id"]) / "build.log").write_text(row["id"], encoding="utf-8")
        with self.unreadable_history():
            with mock.patch.object(jobs, "now", return_value="2026-11-01T00:00:01.000+00:00"):
                jobs.finish(self.data, first, "failed", 1)
        with mock.patch.object(jobs, "now", return_value="2026-11-01T00:00:02.000+00:00"):
            jobs.finish(self.data, second, "success", 0)
        self.recover()
        return first["id"], second["id"]

    def test_late_row_does_not_push_out_a_newer_build(self):
        _, newer = self.late_result(1)
        self.assertEqual([row["id"] for row in history.list_history(self.data)], [newer])
        self.assertTrue((jobs.job_dir(self.data, newer) / "build.log").is_file())
        self.assertEqual(jobs.get_job(self.data, newer)["state"], "success")
        self.assertNotIn("historyPending", self.saved())

    def test_late_row_is_listed_in_the_order_builds_ended(self):
        older, newer = self.late_result(5)
        self.assertEqual([row["id"] for row in history.list_history(self.data)], [older, newer])
        self.assertEqual(history.last_results(self.data), {"lab": "success"})
        for job_id in (older, newer):
            self.assertTrue((jobs.job_dir(self.data, job_id) / "build.log").is_file())

    def test_workspaces_stay_available_with_a_bad_history(self):
        (self.data / "workspaces.json").write_text(json.dumps(
            [{"id": name, "name": name, "path": str(self.data)} for name in ("lab", "desk")]), encoding="utf-8")
        api, args = Api(self.data, {}, None), mock.Mock(command="workspaces", data_dir=str(self.data))
        good = b'{"id": "%s", "workspaceId": "lab", "state": "success"}\n' % (b"d" * 32)
        bad_rows = (b'{"id": 5, "workspaceId": "lab", "state": "failed"}', b'{"id": [], "workspaceId": "lab"}',
                    b'{"id": "x", "workspaceId": []}', b'{"id": "x", "state": "failed"}', b"5", b"not json", b"\xff")
        with mock.patch.object(workspaces, "git_state", return_value={}):
            for bad in bad_rows:
                with self.subTest(bad=bad):
                    (self.data / "history.jsonl").write_bytes(good + bad + b"\n")
                    status, body = api.route("GET", "/api/workspaces", {}, None)
                    self.assertEqual((status, {row["id"]: row["lastResult"] for row in body["result"]}),
                                     (200, {"lab": "success", "desk": None}))
                    self.assertEqual({row["id"]: row["lastResult"] for row in cli.execute(args)[0]},
                                     {"lab": "success", "desk": None})
            with self.unreadable_history():
                status, body = api.route("GET", "/api/workspaces", {}, None)
                self.assertEqual((status, len(body["result"])), (200, 2))
            (self.data / "history.jsonl").write_bytes(good + bad_rows[0] + b"\n")
            with self.assertRaises((ToolError, HttpError)):
                api.route("GET", "/api/history", {}, None)


if __name__ == "__main__":
    unittest.main()
