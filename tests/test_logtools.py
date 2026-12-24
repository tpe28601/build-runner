from pathlib import Path
import codecs
import tempfile
import unittest

from build_runner import ai, logtools


class LogTests(unittest.TestCase):
    def test_build_error_ignores_loose_matches(self):
        cases = (
            ("sample.c(12): error C2065: unknown identifier\n- Done -\n", True),
            ("GenFv: ERROR 3000: Invalid\n- Done -\n", True),
            ("build.py...\n : error 7000: Failed to execute command\n", True),
            ("compiling\n- Failed -\n", True),
            ("lld-link: error: undefined symbol: Foo\n", True),
            # Printed by scripts in builds that did finish: shown in triage, but not a failed build.
            ("ERROR: optional signing key not found, skipped\n- Done -\n", False),
            ("Traceback (most recent call last):\n- Done -\n", False),
            ("GenFw.exe --output error_table.efi\n- Done -\n", False),
            ("0 errors\n- Done -\n", False),
        )
        for text, expected in cases:
            with self.subTest(text=text), tempfile.TemporaryDirectory() as temp:
                path = Path(temp) / "build.log"
                path.write_text(text, encoding="utf-8")
                self.assertEqual(logtools.build_error(logtools.triage(path)) is not None, expected)

    def test_log_search_and_byte_offsets_with_windows_encodings(self):
        for encoding in ("utf-8", "utf-16", "cp950"):
            with self.subTest(encoding=encoding), tempfile.TemporaryDirectory() as temp:
                path = Path(temp) / "build.log"
                first = "測試\r\n".encode(encoding)
                path.write_bytes(first)
                part = logtools.read_from(path, 0)
                self.assertEqual(part["text"], "測試\r\n")
                self.assertEqual(part["nextOffset"], len(first))
                second = "warning: 測試\r\n".encode(encoding)
                if encoding == "utf-16":
                    second = second[2:]
                with path.open("ab") as stream:
                    stream.write(second)
                self.assertEqual(logtools.read_from(path, part["nextOffset"])["text"], "warning: 測試\r\n")
                self.assertEqual(logtools.search(path, "測試", "warning")[0]["line"], 2)

    def test_incremental_read_retries_incomplete_character(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "build.log"
            path.write_bytes(b"start\n\xe6")
            partial = logtools.read_from(path, 0, final=False)
            self.assertEqual(partial, {"text": "start\n", "nextOffset": 6})
            path.write_bytes("start\n測試\n".encode("utf-8"))
            self.assertEqual(logtools.read_from(path, 6)["text"], "測試\n")


# What gcc -fdiagnostics-color=always writes: colours plus "erase to end of line".
GCC_COLOR = ("\x1b[01m\x1b[Ktest.c:1:23:\x1b[m\x1b[K \x1b[01;31m\x1b[Kerror: \x1b[m\x1b[K"
             "'\x1b[01m\x1b[KMISSING\x1b[m\x1b[K' undeclared\n")
GCC_PLAIN = "test.c:1:23: error: 'MISSING' undeclared\n"
STEP = "[Build Runner] ━━ 第 {}／2 步 · Build ━━ build.bat\n"


class ColorAndLengthTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name) / "build.log"

    def write(self, text):
        self.path.write_text(text, encoding="utf-8", newline="")
        return logtools.triage(self.path)

    def test_colored_compiler_error_is_found_like_a_plain_one(self):
        reports = []
        for text in (GCC_PLAIN, GCC_COLOR):
            report = self.write("compiling\n" + text + "- Done -\n")
            found = logtools.build_error(report)
            self.assertIsNotNone(found, text)
            page = logtools.search_page(self.path, "", "error", 0, 10)
            query = logtools.search_page(self.path, "test.c:1:23: error", None, 0, 10)
            reports.append((report["rootError"], found, page, query["matches"]))
            self.assertEqual(logtools.search(self.path, kind="error"), page["matches"])
        self.assertEqual(reports[0], reports[1])
        self.assertEqual((reports[1][0]["line"], reports[1][0]["location"]), (2, "test.c:1"))

    def test_colored_msvc_link_and_result_lines(self):
        for text in ("\x1b[31merror\x1b[0m C2065: x\n", "\x1b[91mlld-link: \x1b[0merror: undefined symbol: Foo\n",
                     "\x1b[31m- Failed -\x1b[0m\n", "\x1b]0;title\x07- Failed -\n"):
            with self.subTest(text=text):
                self.assertIsNotNone(logtools.build_error(self.write(text)))

    def test_raw_log_keeps_its_colors(self):
        self.write(GCC_COLOR)
        self.assertEqual(logtools.read_from(self.path)["text"], GCC_COLOR)
        self.assertEqual(logtools.tail(self.path, 5)["text"], GCC_COLOR)

    def test_ai_prompt_has_no_control_codes(self):
        self.write("compiling\n" + GCC_COLOR)
        for scope in ("around", "tail", "full", "range"):
            with self.subTest(scope=scope):
                prompt = ai.prompt_for({}, self.path, scope=scope, end=2)
                self.assertIn("2: " + GCC_PLAIN.strip(), prompt)
                self.assertNotIn("\x1b", prompt)

    def test_failure_marker_is_kept_after_long_output(self):
        for extra in (201, 5000):
            with self.subTest(extra=extra):
                report = self.write("start\n- Failed -\n" + "Info\n" * extra)
                self.assertEqual(report["result"], "failed")
                self.assertEqual(logtools.build_error(report)["line"], 2)

    def test_a_later_step_does_not_hide_a_failed_one(self):
        report = self.write(STEP.format(1) + "- Failed -\n" + STEP.format(2) + "- Done -\n")
        self.assertEqual((report["result"], logtools.build_error(report)["line"]), ("failed", 2))

    def test_step_header_can_follow_output_without_a_newline(self):
        report = self.write(STEP.format(1) + "- Failed -" + STEP.format(2) + "- Done -\n")
        self.assertEqual(report["result"], "failed")
        report = self.write(STEP.format(1) + "sample.c(12): error C2065: x" + STEP.format(2) + "- Done -\n")
        self.assertEqual(report["rootError"]["location"], "sample.c:12")

    def test_retry_inside_one_step_counts_its_last_result(self):
        report = self.write(STEP.format(1) + "- Failed -\nretry\n- Done -\n" + STEP.format(2) + "ok\n")
        self.assertEqual(report["result"], "success")
        self.assertIsNone(logtools.build_error(report))

    def mixed(self, *parts):
        """A log as the runner makes it: its own notes are UTF-8, each step writes what it likes."""
        path = self.path
        path.write_bytes(b"".join(part if isinstance(part, bytes) else part.encode("utf-8") for part in parts))
        return logtools.triage(path), list(logtools.iter_lines(path))

    def test_cp950_output_does_not_hide_the_step_headers(self):
        header = [STEP.format(number) for number in (1, 2)]
        failure = "\x1b[31m- Failed -\x1b[0m\n"
        for name, first in {
            "early": "測試\n" + failure + "Info\n" * 550,
            "beyond 64 KiB": "x" * 70000 + "\n測試\n" + failure,
            "no final newline": failure + "測試 完成",
        }.items():
            for encoding in ("cp950", "utf-8"):
                with self.subTest(name, encoding=encoding):
                    report, lines = self.mixed(header[0], first.encode(encoding), header[1], "- Done -\n")
                    self.assertEqual((report["result"], logtools.build_error(report)["kind"]), ("failed", "result"))
                    self.assertTrue(any("測試" in line for line in lines))
                    self.assertEqual(sum("第 2／2 步" in line for line in lines), 1)

    def test_retry_inside_a_cp950_step_still_counts_its_last_result(self):
        report, _ = self.mixed(STEP.format(1), "重試\n- Failed -\n- Done -\n".encode("cp950"), STEP.format(2), "ok\n")
        self.assertEqual(report["result"], "success")

    def test_page_shows_the_runner_notes_in_a_cp950_log(self):
        note = "[Build Runner] ━━ 第 1/2 步 ━━\n"
        raw = "測試\n".encode("cp950") + "沒換行".encode("cp950") + note.encode() + "完成\n".encode("cp950")
        self.path.write_bytes(raw)
        text = f"測試\n沒換行{note}完成\n"
        self.assertEqual(logtools.tail(self.path, 50)["text"], text)
        self.assertEqual(logtools.read_from(self.path)["text"], text)
        # While the note is being written its last character may be cut in half.
        end = raw.index("步".encode()) + 1
        self.path.write_bytes(raw[:end])
        first = logtools.read_from(self.path, final=False)
        self.assertEqual((first["text"], first["nextOffset"]), (text[:text.index("步")], end - 1))

    def test_only_a_whole_line_is_a_result(self):
        for text in ("- Failed - 0 tests", "- Failed -: none", "- Done - 3 of 4"):
            with self.subTest(text):
                self.assertEqual(self.write(STEP.format(1) + text + "\n" + "Info\n" * 550)["result"], "unknown")
        for text in ("- Failed -", "  - failed -  ", "\x1b[31m- Failed -\x1b[0m", "50%\r- Failed -\r"):
            with self.subTest(text):
                self.assertEqual(self.write(STEP.format(1) + text + "\n" + STEP.format(2) + "- Done -\n")["result"], "failed")

    def test_ordinary_words_are_not_a_failure(self):
        for text in ("0 errors\n- Done -\n", "retry after failed download\n", "\x1b[33mERROR: optional key skipped\x1b[0m\n"):
            with self.subTest(text=text):
                self.assertIsNone(logtools.build_error(self.write(text)))


class TailTests(unittest.TestCase):
    def test_tail_matches_iter_lines_numbering_for_every_encoding(self):
        for encoding in ("utf-8", "utf-16", "cp950"):
            with self.subTest(encoding=encoding), tempfile.TemporaryDirectory() as temp:
                path = Path(temp) / "build.log"
                lines = [f"line {number} 結尾" for number in range(1, 101)]
                path.write_text("\n".join(lines) + "\n", encoding=encoding, newline="")
                result = logtools.tail(path, 20)
                self.assertEqual(result["text"].splitlines()[-20:], lines[-20:])
                self.assertEqual(result["startLine"], 81)
                self.assertEqual(result["nextOffset"], path.stat().st_size)

    def test_tail_returns_whole_file_when_shorter_than_count(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "build.log"
            path.write_text("a\nb\nc\n", encoding="utf-8", newline="")
            result = logtools.tail(path, 10)
            self.assertEqual(result, {"text": "a\nb\nc\n", "nextOffset": 6, "startLine": 1})

    def test_tail_handles_missing_file_and_no_trailing_newline(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "build.log"
            self.assertEqual(logtools.tail(path, 5), {"text": "", "nextOffset": 0, "startLine": 1})
            path.write_text("a\nb\nc", encoding="utf-8", newline="")
            result = logtools.tail(path, 10)
            self.assertEqual((result["text"], result["startLine"]), ("a\nb\nc", 1))

    def test_tail_final_false_holds_back_incomplete_character(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "build.log"
            path.write_bytes(b"start\n\xe6")
            partial = logtools.tail(path, 5, final=False)
            self.assertEqual((partial["text"], partial["nextOffset"]), ("start\n", 6))
            with path.open("ab") as stream:
                stream.write(b"\xb8\xac" + "試\n".encode("utf-8"))
            self.assertEqual(logtools.read_from(path, partial["nextOffset"])["text"], "測試\n")

    def test_tail_utf16_live_keeps_partial_line(self):
        for encoding in ("utf-16-le", "utf-16-be"):
            with self.subTest(encoding=encoding), tempfile.TemporaryDirectory() as temp:
                path = Path(temp) / "build.log"
                bom = codecs.BOM_UTF16_LE if encoding.endswith("le") else codecs.BOM_UTF16_BE
                data = bom + "first\nsecond\npartial".encode(encoding)   # no trailing newline
                path.write_bytes(data)
                live = logtools.tail(path, 5, final=False)
                # The half-written line must stay partial so line numbers keep matching.
                self.assertEqual((live["text"], live["nextOffset"]), ("first\nsecond\npartial", len(data)))
                with path.open("ab") as stream:
                    stream.write("-done\n".encode(encoding))
                self.assertEqual(logtools.read_from(path, live["nextOffset"], final=True)["text"], "-done\n")
                self.assertEqual(logtools.tail(path, 5)["text"], "first\nsecond\npartial-done\n")

    def test_tail_utf16_live_holds_back_half_code_unit(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "build.log"
            data = codecs.BOM_UTF16_LE + "first\nsecond\n".encode("utf-16-le")
            path.write_bytes(data + b"\x00")   # writer stopped mid code unit
            live = logtools.tail(path, 5, final=False)
            self.assertEqual((live["text"], live["nextOffset"]), ("first\nsecond\n", len(data)))


class ScanCacheTests(unittest.TestCase):
    def test_search_page_and_triage_refresh_after_append(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "build.log"
            path.write_text("normal\nerror C2065: x\n", encoding="utf-8", newline="")
            first = logtools.triage(path)
            self.assertEqual(first["rootError"]["kind"], "msvc")
            self.assertEqual(logtools.search_page(path, "", "error", 0, 100)["total"], 1)
            # Second call at identical size/mtime must hit the cache; appending invalidates it.
            self.assertEqual(logtools.triage(path)["rootError"]["line"], first["rootError"]["line"])
            with path.open("a", encoding="utf-8", newline="") as stream:
                stream.write("error C2065: y\n")
            self.assertEqual(logtools.search_page(path, "", "error", 0, 100)["total"], 2)
            self.assertEqual(len(logtools.triage(path)["errors"]), 2)
