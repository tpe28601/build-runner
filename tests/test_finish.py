"""One build gets one history row, even when its status file cannot be saved."""

from pathlib import Path
import tempfile
import unittest
from unittest import mock

from build_runner import history, jobs


class FinishTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.data = Path(temporary.name)
        self.row = {"id": "a" * 32, "state": "running", "pid": 0, "pidToken": 1, "workspace": "sample",
                    "queuedAt": jobs.now(), "startedAt": jobs.now(), "endedAt": None, "exitCode": None,
                    "artifacts": ["out.bin"]}
        jobs.save(self.data, self.row)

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


if __name__ == "__main__":
    unittest.main()
