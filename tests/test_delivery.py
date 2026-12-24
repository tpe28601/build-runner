"""A delivered file must come from the build it is labelled with."""

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock
import warnings
import zipfile

from build_runner import artifacts, delivery, history, jobs
from build_runner.paths import ToolError, read_json, write_json
from build_runner.web_api import Api, HttpError

ROOT = Path(__file__).resolve().parents[1]
ROM = {"select": ["Build/*.rom"], "dest": "out/{branch}", "required": True,
       "zip": {"enabled": True, "file": "{branch}_{commit7}.zip"}}


def rules(*rows, name="rom"):
    return {"name": name, "rules": [{**ROM, **row} for row in rows or ({},)]}


class RuleTests(unittest.TestCase):
    def test_required_is_kept_only_when_set(self):
        self.assertTrue(artifacts.normalize(rules())["rules"][0]["required"])
        self.assertNotIn("required", artifacts.normalize(rules({"required": False}))["rules"][0])
        with self.assertRaises(ToolError):
            artifacts.normalize(rules({"required": "yes"}))
        self.assertTrue(artifacts.builtin_rom_rule()["rules"][0]["required"])

    def test_secrets_are_masked(self):
        for argv, expected in (
            (["b.bat", "--password=abc", "-r"], ["b.bat", "--password=***", "-r"]),
            (["b.bat", "-token", "abc", "-r"], ["b.bat", "-token", "***", "-r"]),
            (["b.bat", "API_KEY=abc"], ["b.bat", "API_KEY=***"]),
            (["git", "https://me:pw@host/x"], ["git", "https://***@host/x"]),
            (["b.bat", "--bypass", "D:\\token\\a"], ["b.bat", "--bypass", "D:\\token\\a"]),
        ):
            self.assertEqual(delivery.mask(argv), expected)


class ExecuteTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        (self.root / "Build").mkdir()
        self.rom = self.root / "Build" / "BIOS.rom"
        self.rom.write_bytes(b"FIRST")

    def leftovers(self):
        return [str(path.relative_to(self.root)) for path in self.root.rglob("*")
                if path.is_file() and path != self.rom and path.parent != self.rom.parent]

    def test_source_changed_after_preview_is_refused(self):
        (self.root / "Build" / "other.rom").write_bytes(b"other")
        for only in (False, True):
            with self.subTest(zip_only=only):
                self.rom.write_bytes(b"FIRST")
                config = artifacts.normalize(rules({"required": False, "zip": {"enabled": True, "file": "a.zip", "only": only}}))
                plan = artifacts.preview(self.root, config, {})
                stamp = self.rom.stat()
                self.rom.write_bytes(b"OTHER")   # same size and same time: only the content tells
                os.utime(self.rom, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
                result = artifacts.execute(plan)
                self.assertEqual((result["files"], result["archives"]), ([], []))
                self.assertIn("重新預覽", result["errors"][0]["message"])
                self.assertEqual(self.leftovers(), [])

    def test_required_rule_publishes_everything_or_nothing(self):
        (self.root / "blocked").write_text("not a folder")
        plan = artifacts.preview(self.root, artifacts.normalize(rules({}, {"dest": "blocked"})), {})
        result = artifacts.execute(plan)
        self.assertEqual((result["files"], result["archives"]), ([], []))
        self.assertTrue(result["errors"])
        self.assertEqual(self.leftovers(), ["blocked"])

    def test_damaged_zip_is_not_published(self):
        plan = artifacts.preview(self.root, artifacts.normalize(rules()), {})
        with mock.patch.object(zipfile.ZipFile, "testzip", return_value="BIOS.rom"):
            result = artifacts.execute(plan)
        self.assertEqual((result["files"], result["archives"]), ([], []))
        self.assertEqual(self.leftovers(), [])

    def test_optional_rule_still_delivers_the_files_that_work(self):
        (self.root / "blocked").write_text("not a folder")
        config = artifacts.normalize(rules({"required": False}, {"required": False, "dest": "blocked"}))
        result = artifacts.execute(artifacts.preview(self.root, config, {"branch": "b"}))
        self.assertEqual(len(result["files"]), 1)
        self.assertTrue(result["errors"])


@unittest.skipUnless(os.name == "nt", "Runs real Windows jobs")
class DeliveryTests(unittest.TestCase):
    def setUp(self):
        warnings.simplefilter("ignore", ResourceWarning)   # job runners outlive the call that starts them
        temporary = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name).resolve()
        self.data, self.repo = root / "data", root / "repo"
        (self.repo / "Build").mkdir(parents=True)
        self.rom = self.repo / "Build" / "BIOS.rom"
        self.git("init", "-q", "-b", "base")
        (self.repo / ".gitignore").write_text("Build/\nout/\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "base")
        self.git("branch", "target")
        write_json(self.data / "workspaces.json", [{"id": "ws", "name": "Sample", "path": str(self.repo)}])
        self.rule()
        self.api = Api(self.data, {"version": "0"}, None)

    def git(self, *args):
        return subprocess.run(["git", "-C", str(self.repo), "-c", "user.name=Sample",
                               "-c", "user.email=sample@example.invalid", "-c", "commit.gpgsign=false", *args],
                              capture_output=True, check=True, text=True).stdout.strip()

    def rule(self, *rows, name="rom"):
        write_json(self.data / "artifacts" / f"{name}.json", rules(*rows, name=name))

    def build(self, code="print('nothing')", *, cli=False, checkout=None, artifacts="rom", **options):
        write_json(self.data / "recipes" / "sample.json", {
            "name": "sample", "artifacts": artifacts, "steps": [{"argv": [sys.executable, "-c", code]}]})
        if cli:
            run = subprocess.run([sys.executable, "-m", "build_runner.cli", "--data-dir", str(self.data), "--json", "run",
                                  "--workspace", "Sample", "--recipe", "sample", "--wait"],
                                 cwd=ROOT, capture_output=True, encoding="utf-8", timeout=40)
            return run.returncode, json.loads(run.stdout)["result"]
        workspace = {"id": "ws", "name": "Sample", "path": str(self.repo)}
        rows, _ = jobs.start_many(self.data, [workspace], "sample", checkouts=checkout and [checkout], **options)
        return jobs.wait(self.data, rows[0]["id"])

    def write_rom(self, content):
        return f"open(r'{self.rom}', 'wb').write({content!r})"

    def delivered(self):
        return sorted(path.name for path in (self.repo / "out").rglob("*") if path.is_file()) if (self.repo / "out").exists() else []

    def zipped(self, row):
        archive = next(path for path in row["artifacts"] if path.endswith(".zip"))
        with zipfile.ZipFile(archive) as stream:
            return {name: stream.read(name) for name in stream.namelist()}

    def test_missing_or_old_rom_fails_the_job_everywhere(self):
        for content in (None, b"OLD"):
            with self.subTest(content=content):
                if content:
                    self.rom.write_bytes(content)
                code, row = self.build(cli=True)
                self.assertEqual((code, row["state"], row["exitCode"]), (1, "failed", 0), row)
                self.assertIn("必要的產出物", row["message"])
                self.assertEqual(self.delivered(), [])
                self.assertEqual(jobs.get_job(self.data, row["id"])["state"], "failed")
                self.assertEqual(history.list_history(self.data)[-1]["state"], "failed")
        self.assertIn("BIOS.rom", row["message"])

    def test_old_rom_left_by_the_job_just_before_is_not_reused(self):
        self.assertEqual(self.build(self.write_rom(b"NEW"))["state"], "success")
        self.assertEqual(self.build()["state"], "failed")

    def test_copy_of_an_old_file_with_its_old_time_is_not_new(self):
        old = self.repo / "FV.rom"
        old.write_bytes(b"OLD")
        os.utime(old, (time.time() - 3600,) * 2)
        self.assertEqual(self.build(f"import shutil; shutil.copy2(r'{old}', r'{self.rom}')")["state"], "failed")

    def test_identical_rebuild_passes_and_is_recorded(self):
        for _ in range(2):
            row = self.build(self.write_rom(b"SAME"))
            self.assertEqual((row["state"], row["artifactErrors"]), ("success", []), row)
            self.assertEqual(list(self.zipped(row).values()), [b"SAME"])
        manifest = read_json(jobs.job_dir(self.data, row["id"]) / "manifest.json")
        self.assertEqual((manifest["jobId"], manifest["source"]["commit"]), (row["id"], self.git("rev-parse", "HEAD")))
        self.assertEqual((manifest["source"]["branch"], manifest["source"]["detached"]), ("base", False))
        self.assertIs(manifest["source"]["dirty"], False)
        [entry] = manifest["files"]
        self.assertEqual((entry["path"], entry["size"], entry["sha256"], entry["fresh"]),
                         ("Build/BIOS.rom", 4, hashlib.sha256(b"SAME").hexdigest(), True))
        self.assertEqual(manifest["delivered"], row["artifacts"])

    def test_same_content_as_before_is_delivered_but_pointed_out(self):
        self.rom.write_bytes(b"OLD")
        os.utime(self.rom, (time.time() - 3600,) * 2)
        row = self.build(f"import os; os.utime(r'{self.rom}', None)")   # only the time changes
        self.assertEqual(row["state"], "success")
        self.assertIn("完全相同", row["artifactWarnings"][0])
        [entry] = read_json(jobs.job_dir(self.data, row["id"]) / "manifest.json")["files"]
        self.assertIs(entry["sameAsBefore"], True)
        row = self.build(self.write_rom(b"NEW"))
        self.assertNotIn("artifactWarnings", row)
        [entry] = read_json(jobs.job_dir(self.data, row["id"]) / "manifest.json")["files"]
        self.assertIs(entry["sameAsBefore"], False)

    def collected(self, *, age, action):
        """What a required rule collects when *action* runs as the step on a file *age* seconds old."""
        old = self.repo / "Build" / "kept.bin"
        old.write_bytes(b"OLD")
        os.utime(old, (time.time() - age,) * 2)
        folder = self.data / "jobs" / ("a" * 32)
        folder.mkdir(parents=True, exist_ok=True)
        config = artifacts.normalize(rules({"required": True}))
        plan = {"workspacePath": str(self.repo), "artifactRules": config}
        begun = delivery.begin(folder, plan, {"id": "a" * 32})
        action(old)
        files, problems, _ = delivery.collect(folder, plan, delivery.context_of(plan, {"id": "a" * 32}), begun)
        self.rom.unlink(missing_ok=True)
        return [entry["path"] for entry in files], bool(problems)

    def test_copy_that_keeps_a_recent_time_is_not_new(self):
        for age in (0.05, 0.5, 1.9, 10):
            with self.subTest(age=age):
                self.assertEqual(self.collected(age=age, action=lambda old: shutil.copy2(old, self.rom)), ([], True))
        self.assertEqual(self.collected(age=0.5, action=lambda old: self.rom.write_bytes(b"NEW")), (["Build/BIOS.rom"], False))
        self.assertEqual([path.name for path in self.repo.glob(".build-runner-*")], [])

    def test_optional_old_file_cannot_become_required_later(self):
        self.rule({"required": False}, name="loose")
        self.rom.write_bytes(b"OLD")
        os.utime(self.rom, (time.time() + 3600,) * 2)   # looks newer than the build
        row = self.build(artifacts="loose")
        self.assertIn("BIOS.rom", row["artifactWarnings"][0])
        with self.assertRaises(ToolError):
            self.package(row["id"], preview_only=True)
        self.assertEqual(len(self.package(row["id"], preview_only=True, name="loose")["files"]), 1)
        new = self.build(self.write_rom(b"NEW"), artifacts="loose")
        self.assertEqual(len(self.package(new["id"], preview_only=True)["files"]), 1)

    def test_snapshot_without_that_proof_cannot_become_required(self):
        row = self.build(self.write_rom(b"NEW"))
        path = jobs.job_dir(self.data, row["id"]) / "manifest.json"
        write_json(path, {**read_json(path), "version": 1})
        with self.assertRaises(ToolError):
            self.package(row["id"], preview_only=True)

    def switching_step(self):
        self.git("switch", "-q", "target")
        self.git("commit", "-q", "--allow-empty", "-m", "newer")
        self.git("switch", "-q", "base")
        return (f"import subprocess; subprocess.check_call(['git', '-C', r'{self.repo}', 'switch', '-q', 'target']); "
                + self.write_rom(b"NEW"))

    def test_source_that_changes_during_the_build_is_not_delivered(self):
        step = self.switching_step()
        row = self.build(step)
        self.assertEqual((row["state"], row["artifacts"], self.delivered()), ("failed", [], []))
        self.assertIn(self.git("rev-parse", "--short=7", "target"), row["message"])
        self.git("switch", "-q", "base")
        self.rule({"required": False})
        row = self.build(step)
        self.assertEqual(row["state"], "success")
        self.assertIn("版本", " ".join(row["artifactWarnings"]))
        manifest = read_json(jobs.job_dir(self.data, row["id"]) / "manifest.json")
        self.assertEqual((manifest["source"]["commit"], manifest["sourceAtDelivery"]["commit"]),
                         (self.git("rev-parse", "base"), self.git("rev-parse", "target")))

    def test_source_that_cannot_be_read_afterwards_is_pointed_out(self):
        begun = {"source": {"commit": "a" * 40, "submodules": []}}
        for after, stops in (({"commit": None, "submodules": None}, False), ({"commit": "a" * 40, "submodules": []}, None),
                             ({"commit": "b" * 40, "submodules": []}, True)):
            with self.subTest(after=after):
                found = delivery.source_change(begun["source"], after)
                self.assertEqual(found and found[0], stops)

    def test_changed_submodules(self):
        def state(commit, matches):
            return {"commit": "a" * 40, "submodules": [{"path": "sub", "commit": commit, "matches": matches}]}
        # A step that updates the submodule to the recorded version is normal; any other version is not.
        self.assertIs(delivery.source_change(state("1" * 40, False), state("2" * 40, True))[0], False)
        self.assertIs(delivery.source_change(state("1" * 40, True), state("2" * 40, False))[0], True)
        self.assertIsNone(delivery.source_change(state("1" * 40, False), state("1" * 40, False)))

    def test_required_delivery_needs_its_manifest(self):
        blocked = (f"import pathlib; [(folder / 'manifest.json').mkdir() for folder in pathlib.Path(r'{self.data / 'jobs'}').iterdir()"
                   " if (folder / 'steps.started').exists()]; ")
        row = self.build(blocked + self.write_rom(b"NEW"))
        self.assertEqual((row["state"], row["artifacts"], self.delivered()), ("failed", [], []))
        self.assertNotIn("artifactSnapshot", row)

    def test_failure_to_finish_the_manifest_takes_the_files_back(self):
        real, calls = delivery.write_json, []

        def write(path, value):
            calls.append(path)
            if len(calls) == 2:
                raise PermissionError("locked")
            real(path, value)
        folder = self.data / "jobs" / ("b" * 32)
        folder.mkdir(parents=True)
        plan = {"workspacePath": str(self.repo), "artifactRules": artifacts.normalize(rules({"required": True}))}
        row = {"id": "b" * 32, "argv": [], "branch": "base"}
        begun = delivery.begin(folder, plan, row)
        self.rom.write_bytes(b"NEW")
        with mock.patch.object(delivery, "write_json", write):
            self.assertIn("locked", delivery.deliver(folder, plan, row, begun))
        self.assertEqual((row["artifacts"], self.delivered()), ([], []))

    def test_required_rule_leaves_old_files_out_of_the_package(self):
        (self.repo / "Build" / "LAST_WEEK.rom").write_bytes(b"OLD")
        row = self.build(self.write_rom(b"NEW"))
        self.assertEqual((row["state"], self.zipped(row)), ("success", {"BIOS.rom": b"NEW"}))
        self.assertIn("LAST_WEEK.rom", row["artifactWarnings"][0])

    def test_unwritable_destination_fails_the_job(self):
        blocked = self.repo / "Build" / "blocked"
        blocked.write_text("not a folder")
        row = self.build(self.write_rom(b"NEW"), artifact_dest=str(blocked))
        self.assertEqual((row["state"], row["exitCode"], row["artifacts"]), ("failed", 0, []))
        self.assertTrue(row["artifactErrors"])

    def test_optional_rule_keeps_success_and_marks_old_files(self):
        self.rule({"required": False})
        self.rom.write_bytes(b"OLD")
        os.utime(self.rom, (time.time() - 60,) * 2)
        row = self.build()
        self.assertEqual((row["state"], len(row["artifacts"])), ("success", 2))
        self.assertIn("BIOS.rom", row["artifactWarnings"][0])

    def package(self, job_id, preview_only=False, name="rom"):
        plan = self.api.preview_artifacts({"workspaceId": "ws", "name": name, "jobId": job_id})[1]["result"]
        return plan if preview_only else self.execute(plan)

    def execute(self, plan):
        task = self.api.execute_artifacts({"previewId": plan["previewId"], "confirm": True})[1]["result"]
        deadline = time.monotonic() + 10
        while self.api.artifact_tasks[task["id"]]["state"] == "running" and time.monotonic() < deadline:
            time.sleep(0.02)
        return self.api.artifact_tasks[task["id"]]

    def test_repackaging_an_older_job_gives_that_jobs_files(self):
        first = self.build(self.write_rom(b"ROM_A"))
        before = self.package(first["id"], preview_only=True)
        second = self.build(self.write_rom(b"ROM_B"), checkout={"target": "target", "submodule": False})
        self.assertEqual((second["state"], self.rom.read_bytes()), ("success", b"ROM_B"))
        for plan in (before, self.package(first["id"], preview_only=True)):
            task = self.execute(plan)
            self.assertEqual(task["state"], "success", task)
            path = Path(task["result"]["files"][0]["destination"])
            self.assertEqual((path.parent.name, path.read_bytes()), ("base", b"ROM_A"))
            with zipfile.ZipFile(task["result"]["archives"][0]["destination"]) as archive:
                self.assertEqual([archive.read(name) for name in archive.namelist()], [b"ROM_A"])

    def test_older_job_without_saved_files_is_refused(self):
        row = self.build(self.write_rom(b"ROM_A"), artifacts=None)
        self.assertEqual(row["state"], "success")
        with self.assertRaises(HttpError) as raised:
            self.package(row["id"])
        self.assertEqual(raised.exception.response["error"]["code"], "ARTIFACT_SNAPSHOT_MISSING")
        # The current folder stays available, without the label of a job.
        plan = self.api.preview_artifacts({"workspaceId": "ws", "name": "rom"})[1]["result"]
        self.assertEqual(self.execute(plan)["state"], "success")

    def test_damaged_saved_file_is_refused(self):
        row = self.build(self.write_rom(b"ROM_A"))
        [saved] = (jobs.job_dir(self.data, row["id"]) / "outputs").iterdir()
        saved.write_bytes(b"ROM_X")
        self.assertEqual(self.package(row["id"])["state"], "failed")


if __name__ == "__main__":
    unittest.main()
