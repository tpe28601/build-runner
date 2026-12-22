"""紀錄頁終端機的上色與控制碼處理（用 Node 跑 logterm.js 的純函式）。"""

from pathlib import Path
import json
import shutil
import subprocess
import unittest

UI = Path(__file__).resolve().parents[1] / "ui"
RED, YELLOW, GREEN, BLUE, RESET = "\x1b[31m", "\x1b[33m", "\x1b[32m", "\x1b[34m", "\x1b[0m"


@unittest.skipUnless(shutil.which("node"), "需要 Node 才能執行 logterm.js 的函式")
class LogTermPaintTests(unittest.TestCase):
    def paint(self, *lines, bright=False, start=0):
        script = (f"require({json.dumps(str(UI / 'logterm.js'))});"
                  f"const state = {{ colored: false, bright: {json.dumps(bright)} }};"
                  f"console.log(JSON.stringify({json.dumps(lines)}.map((line) => LogTerm.paint(line, state, {start}))));")
        out = subprocess.run(["node", "-e", script], capture_output=True, text=True, encoding="utf-8", timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout)

    def test_lines_without_colours_get_cmd_colours_by_content(self):
        self.assertEqual(
            self.paint("a.c(1): error C2065: x", "a.c(1): warning C4244: x", "- Done -", "Building ... a.inf", "a.c"),
            [RED + "a.c(1): error C2065: x" + RESET, YELLOW + "a.c(1): warning C4244: x" + RESET,
             GREEN + "- Done -" + RESET, BLUE + "Building ... a.inf" + RESET, "a.c"])

    def test_dark_theme_uses_the_bright_variants(self):
        self.assertEqual(self.paint("fatal: x", bright=True), ["\x1b[91mfatal: x" + RESET])

    def test_step_header_drops_the_tool_prefix(self):
        self.assertEqual(self.paint("[Build Runner] ━━ 第 1／2 步 ━━ a.bat"),
                         ["\x1b[1;34m━━ 第 1／2 步 ━━ a.bat" + RESET])

    def test_colours_in_the_log_win_and_carry_over_until_reset(self):
        self.assertEqual(self.paint("\x1b[36merror in cyan", "error still cyan", "end\x1b[0m", "error"),
                         ["\x1b[36merror in cyan", "error still cyan", "end\x1b[0m", RED + "error" + RESET])

    def test_tool_marker_ends_a_colour_left_open_by_the_step(self):
        self.assertEqual(self.paint("\x1b[1;32mopen", "[Build Runner] ok"),
                         ["\x1b[1;32mopen", RESET + BLUE + "[Build Runner] ok" + RESET])

    def test_other_control_codes_are_removed(self):
        self.assertEqual(self.paint("a\x1b[2J\x1b[5;5Hb\x1b]0;title\x07c\x1b]52;c;eA==\x1b\\d\x1bce\x07\x00f\tg\r"),
                         ["abcdef\tg\r"])

    def test_rest_of_a_line_already_on_screen_keeps_the_line_colour(self):
        self.assertEqual(self.paint("link: fatal error", start=6), [RED + "fatal error" + RESET])


if __name__ == "__main__":
    unittest.main()
