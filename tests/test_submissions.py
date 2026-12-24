"""One press of 開始 Build makes one batch, however the answer gets lost."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest import mock
import warnings

from build_runner import jobs, submissions
from build_runner.paths import ToolError, read_json, write_json
from build_runner.web_api import Api, HttpError


class Crash(BaseException):
    """The process ends here."""


@unittest.skipUnless(os.name == "nt", "Runs real Windows jobs")
class SubmissionTests(unittest.TestCase):
    def setUp(self):
        warnings.simplefilter("ignore", ResourceWarning)
        temporary = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.data = self.root / "data"
        self.places = []
        for number in range(3):
            folder = self.root / f"Package {number}"
            folder.mkdir()
            self.places.append({"id": f"ws{number}", "name": f"Package {number}", "path": str(folder)})
        write_json(self.data / "workspaces.json", self.places)
        self.recipe("quick", "echo built>>built.txt")
        self.api = Api(self.data, {"version": "0"}, None)

    def recipe(self, name, command):
        write_json(self.data / "recipes" / f"{name}.json", {"name": name, "steps": [{"argv": ["cmd.exe", "/d", "/c", command]}]})

    def submit(self, request="press-1", places=("ws0", "ws1", "ws2"), recipe="quick", **extra):
        body = {"workspaceIds": list(places), "recipe": recipe, **extra}
        if request:
            body["requestId"] = request
        return self.api.route("POST", "/api/jobs", {}, body)

    def finish(self):
        for row in jobs.list_jobs(self.data):
            jobs.wait(self.data, row["id"])

    def built(self):
        """How many times each package was really built."""
        files = [Path(place["path"]) / "built.txt" for place in self.places]
        return [len(file.read_text().split()) if file.is_file() else 0 for file in files]

    def folders(self):
        root = self.data / "jobs"
        return [folder.name for folder in root.iterdir() if folder.is_dir() and not folder.name.startswith(".")]

    def test_failure_while_preparing_leaves_nothing(self):
        for failing in (1, 2, 3):
            with self.subTest(job=failing):
                real, calls = jobs.create_queued_job, []

                def create(*args, **kwargs):
                    calls.append(1)
                    if len(calls) == failing:
                        raise OSError("disk full")
                    return real(*args, **kwargs)
                with mock.patch.object(jobs, "create_queued_job", create), self.assertRaises(OSError):
                    self.submit()
                self.assertEqual((jobs.list_jobs(self.data), self.folders(), self.built()), ([], [], [0, 0, 0]))
        status, answer = self.submit()   # the same press again, now that there is room
        self.finish()
        self.assertEqual((status, len(answer["result"]), self.built()), (201, 3, [1, 1, 1]))

    def test_failure_to_record_the_batch_leaves_nothing(self):
        with mock.patch.object(submissions, "commit", side_effect=OSError("disk full")), self.assertRaises(OSError):
            self.submit()
        self.assertEqual((jobs.list_jobs(self.data), self.folders()), ([], []))

    def test_same_request_returns_the_same_jobs(self):
        first = self.submit()[1]["result"]
        write_json(self.data / "recipes" / "quick.json", {"broken": True})   # later changes do not matter
        status, again = self.submit()
        self.assertEqual((status, [row["id"] for row in again["result"]]), (200, [row["id"] for row in first]))
        self.assertEqual([warning["code"] for warning in again["warnings"]], ["REQUEST_REPLAYED"])
        self.finish()
        self.submit()
        self.finish()
        self.assertEqual((len(jobs.list_jobs(self.data)), self.built()), (3, [1, 1, 1]))

    def test_same_request_with_other_content_is_refused(self):
        self.submit()
        for change in ({"places": ("ws0",)}, {"recipe": "other"}, {"checkout": {"target": "main"}}, {"artifactRule": ""}):
            with self.subTest(change=change), self.assertRaises(HttpError) as raised:
                self.submit(**change)
            self.assertEqual((raised.exception.status, raised.exception.response["error"]["code"]),
                             (409, "REQUEST_ID_CONFLICT"))
        self.assertEqual(len(jobs.list_jobs(self.data)), 3)

    def test_requests_at_the_same_moment_make_one_batch(self):
        barrier = threading.Barrier(4)

        def press(_):
            barrier.wait()
            return [row["id"] for row in self.submit()[1]["result"]]
        with ThreadPoolExecutor(4) as pool:
            answers = list(pool.map(press, range(4)))
        self.finish()
        self.assertEqual((len({tuple(answer) for answer in answers}), self.built()), (1, [1, 1, 1]))

    def test_a_new_press_builds_again(self):
        for request in ("press-1", "press-2", None, None):
            self.submit(request)
        self.finish()
        rows = jobs.list_jobs(self.data)
        self.assertEqual((len(rows), len({row["batchId"] for row in rows}), self.built()), (12, 4, [4, 4, 4]))

    def test_error_after_the_batch_is_recorded_still_answers_with_the_jobs(self):
        with mock.patch.object(jobs, "dispatch", side_effect=OSError("cannot start")):
            status, answer = self.submit()
        self.assertEqual((status, len(answer["result"])), (201, 3))
        self.assertIn("DISPATCH_DELAYED", [warning["code"] for warning in answer["warnings"]])
        self.api.route("GET", "/api/jobs", {}, None)   # the page's next refresh starts them
        self.finish()
        self.assertEqual(self.built(), [1, 1, 1])

    def test_crash_at_every_point_never_builds_twice(self):
        def halfway(data, record, **_):
            pending = data / "jobs" / record["jobIds"][0] / "status.pending.json"
            os.replace(pending, pending.with_name("status.json"))
            raise Crash
        points = {
            "before the record": (mock.patch.object(submissions, "commit", side_effect=Crash), False),
            "after the record": (mock.patch.object(submissions, "promote", side_effect=Crash), True),
            "between two jobs": (mock.patch.object(submissions, "promote", halfway), True),
            "before starting": (mock.patch.object(jobs, "dispatch", side_effect=Crash), True),
        }
        for number, (name, (patch, recorded)) in enumerate(points.items(), 1):
            with self.subTest(name):
                with patch, self.assertRaises(Crash):
                    self.submit(name.replace(" ", "-"))
                status, answer = self.submit(name.replace(" ", "-"))
                self.assertEqual((status, len(answer["result"])), (200 if recorded else 201, 3))
                self.finish()
                self.assertEqual(self.built(), [number] * 3)
                self.assertEqual(list((self.data / "jobs" / ".batches").glob("*.new.json")), [])

    @contextmanager
    def stuck(self, *numbers):
        """Another program keeps these jobs' files open: they cannot be published yet."""
        real = os.replace

        def replace(source, target):
            if Path(source).name == "status.pending.json" and read_json(Path(source))["workspaceId"] in {f"ws{n}" for n in numbers}:
                raise PermissionError(5, "in use")
            return real(source, target)
        with mock.patch.object(os, "replace", replace):
            yield

    def test_accepted_batch_keeps_its_jobs_while_they_cannot_be_published(self):
        for number, stuck in enumerate(((0,), (1,), (0, 1, 2)), 1):
            with self.subTest(stuck=stuck):
                press = f"stuck-{number}"
                with self.stuck(*stuck):
                    first = self.submit(press)[1]
                    ids = [row["id"] for row in first["result"]]
                    self.assertIn("DISPATCH_DELAYED", [warning["code"] for warning in first["warnings"]])
                    status, again = self.submit(press)
                    self.assertEqual((status, [row["id"] for row in again["result"]]), (200, ids))
                    listed = self.api.route("GET", "/api/jobs", {}, None)[1]["result"]
                    self.assertEqual([row["id"] for row in listed if row["id"] in ids], ids[::-1])
                    self.assertEqual({jobs.get_job(self.data, job_id)["state"] for job_id in ids}, {"queued"})   # none starts alone
                    waiting = jobs.get_job(self.data, ids[stuck[0]])
                    self.assertIs(waiting["publishing"], True)
                    for change in (jobs.stop, jobs.restart):
                        with self.assertRaises(ToolError) as raised:
                            change(self.data, waiting["id"])
                        self.assertEqual(raised.exception.code, "JOB_BUSY")
                self.finish()
                for job_id in ids:
                    row = jobs.wait(self.data, job_id)
                    self.assertEqual((row["state"], "publishing" in row), ("success", False))
                self.assertEqual(self.built(), [number] * 3)

    def test_brief_lock_while_publishing_is_waited_out(self):
        real, calls = os.replace, []

        def replace(source, target):
            if Path(source).name == "status.pending.json" and len(calls) < 3:
                calls.append(1)
                raise PermissionError(5, "in use")
            return real(source, target)
        with mock.patch.object(os, "replace", replace):
            answer = self.submit()[1]
        self.assertNotIn("DISPATCH_DELAYED", [warning["code"] for warning in answer["warnings"]])
        self.finish()

    def test_waiting_for_a_job_that_is_not_published_yet(self):
        with self.stuck(0):
            job_id = self.submit(places=("ws0",))[1]["result"][0]["id"]
        self.assertEqual(jobs.wait(self.data, job_id)["state"], "success")

    def test_clean_up_leaves_accepted_jobs_alone(self):
        with self.stuck(0, 1, 2):
            ids = [row["id"] for row in self.submit()[1]["result"]]
            for path in (self.data / "jobs").rglob("*"):
                os.utime(path, (0, 0))
            self.assertEqual(jobs.sweep_orphans(self.data), [])
        jobs.resume(self.data)
        for job_id in ids:
            jobs.wait(self.data, job_id)
        self.assertEqual(self.built(), [1, 1, 1])

    def test_restarted_server_finishes_a_recorded_batch(self):
        with mock.patch.object(submissions, "promote", side_effect=Crash), self.assertRaises(Crash):
            self.submit()
        self.assertEqual(jobs.list_jobs(self.data), [])
        jobs.resume(self.data)
        self.finish()
        self.assertEqual(self.built(), [1, 1, 1])

    def test_deleted_jobs_are_not_built_again_by_a_late_retry(self):
        rows = self.submit()[1]["result"]
        self.finish()
        for row in rows:
            jobs.remove_job_dir(self.data, row["id"])
        with self.assertRaises(HttpError) as raised:
            self.submit()
        self.assertEqual(raised.exception.response["error"]["code"], "REQUEST_ID_CONFLICT")

    def test_no_preset_and_the_default_values_are_different_requests(self):
        table = {"name": "Table", "params": [{"key": "label", "flag": "-label", "type": "value", "default": "A"}],
                 "presets": {"B": {"label": "B"}}}
        write_json(self.data / "paramsets" / "table.json", table)
        write_json(self.data / "recipes" / "labels.json", {"name": "labels", "paramset": "table", "steps": [
            {"argv": ["cmd.exe", "/d", "/c", "echo"], "useParams": True, "preset": "B"}]})
        [row] = self.submit(places=("ws0",), recipe="labels")[1]["result"]
        self.assertIn("B", row["argvPreview"][0])
        with self.assertRaises(HttpError) as raised:
            self.submit(places=("ws0",), recipe="labels", preset="")
        self.assertEqual(raised.exception.response["error"]["code"], "REQUEST_ID_CONFLICT")
        self.assertEqual(self.submit(places=("ws0",), recipe="labels", params={})[0], 200)   # the same thing
        self.finish()

    def test_old_records_are_dropped_and_bad_ids_refused(self):
        self.submit()
        folder = self.data / "jobs" / ".batches"
        [record] = folder.glob("*.json")
        os.utime(record, (0, 0))
        self.submit("press-2", places=("ws0",))
        self.assertFalse(record.exists())
        for bad in ("../x", "a" * 200, 7, " "):
            with self.subTest(bad=bad), self.assertRaises((ToolError, HttpError)):
                self.submit(bad)
        self.finish()

    def test_command_line_and_agents_can_retry_too(self):
        import mcp_server
        ids = {jobs.start(self.data, self.places[0], "quick", request_id="cli-1")[0]["id"] for _ in range(2)}
        server = mcp_server.Server(self.data)
        agent = {server.start_build("Package 1", "quick", requestId="mcp-1")["jobId"] for _ in range(2)}
        self.finish()
        self.assertEqual((len(ids), len(agent), self.built()), (1, 1, [1, 1, 0]))


if __name__ == "__main__":
    unittest.main()
