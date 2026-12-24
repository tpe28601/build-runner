"""Small JSON files are read and replaced by several processes at once."""

from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest import mock

from build_runner.paths import read_json, write_json


class ReadTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "status.json"
        write_json(self.path, {"n": 0})

    def denied(self, times):
        real, left = Path.read_text, [None] * times

        def read(path, *args, **kwargs):
            if left:
                left.pop()
                raise PermissionError(13, "Permission denied")
            return real(path, *args, **kwargs)
        return mock.patch.object(Path, "read_text", read)

    def test_file_being_replaced_is_read_a_moment_later(self):
        with self.denied(3):
            self.assertEqual(read_json(self.path), {"n": 0})

    def test_file_that_stays_denied_is_still_reported(self):
        started = time.monotonic()
        with self.denied(10_000), self.assertRaises(PermissionError):
            read_json(self.path)
        self.assertLess(time.monotonic() - started, 3)

    def test_missing_file_is_answered_at_once(self):
        with mock.patch("build_runner.paths.time.sleep", side_effect=AssertionError("waited")):
            self.assertEqual(read_json(self.path.with_name("none.json"), "default"), "default")

    def test_reading_while_another_thread_keeps_writing(self):
        stop = threading.Event()

        def write():
            number = 0
            while not stop.is_set():
                number += 1
                try:
                    write_json(self.path, {"n": number})
                except PermissionError:
                    pass   # the tight loop below can starve the writer; only reading is tested
        writer = threading.Thread(target=write)
        writer.start()
        try:
            until = time.monotonic() + 3
            while time.monotonic() < until:
                self.assertIn("n", read_json(self.path))
        finally:
            stop.set()
            writer.join()


if __name__ == "__main__":
    unittest.main()
