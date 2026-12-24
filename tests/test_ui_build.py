"""Build 頁的檢查與送出流程（用 Node 跑 build.js 裡的函式）。"""

from pathlib import Path
import json
import re
import shutil
import subprocess
import unittest

BUILD = (Path(__file__).resolve().parents[1] / "ui" / "build.js").read_text(encoding="utf-8")

PAGE = """
const elements = {};
const $ = (id) => elements[id] ||= {};
const dockStatus = (tone) => { $("dock-status").tone = tone; };
const announce = () => {};
const warningText = (warning) => warning.code;
const REQUEST_KEY = "br.pendingRequest";
const stored = {};
const sessionStorage = {
  getItem: (key) => stored[key] ?? null, setItem: (key, value) => { stored[key] = value; }, removeItem: (key) => { delete stored[key]; },
};
let target = "target";
const buildBody = () => ({ recipe: "sample", checkout: { target: target.trim(), force: true } });
const calls = [];
let answers = {};   // path → list of functions, used in order; the last one stays
const api = (path, method, body) => {
  calls.push([path, body]);
  const list = answers[path];
  return (list.length > 1 ? list.shift() : list[0])(body);
};
const later = () => { let done; const promise = new Promise((resolve) => { done = resolve; }); return [promise, done]; };
const fail = (status, code) => () => Promise.reject(Object.assign(new Error("x"), { status, code }));
const sent = () => calls.filter(([path]) => path === "/jobs").map(([, body]) => body);
const drops = { warnings: [{ code: "CHECKOUT_DISCARDS" }], checkoutToken: "T1" };
const fine = { warnings: [], checkoutToken: "T0" };
const made = async () => ({ result: [{ id: "1" }], warnings: [] });
let build;
const load = () => { build = { check: null, checkTimer: 0, request: null }; build.request = JSON.parse(sessionStorage.getItem(REQUEST_KEY)); };
load();
const press = () => submitBuild().catch((error) => "error " + (error.code || error.status || ""));
"""


@unittest.skipUnless(shutil.which("node"), "需要 Node 才能執行 build.js 的函式")
class SubmitTests(unittest.TestCase):
    def run_page(self, script):
        source = re.search(r"^const blockingWarnings = .*$", BUILD, re.M)[0] + "\n"
        for name in ("scheduleCheck", "newCheck", "showCheck", "pendingRequest", "storeRequest", "settleRequest", "submitBuild"):
            found = re.search(rf"^(?:async )?function {name}\(.*?^\}}", BUILD, re.M | re.S)
            self.assertIsNotNone(found, f"build.js 沒有 {name}")
            source += found[0] + "\n"
        out = subprocess.run(["node", "-e", PAGE + source + "(async () => { const out = {};" + script +
                              "console.log(JSON.stringify(out)); process.exit(0); })();"],
                             capture_output=True, text=True, encoding="utf-8", timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout)

    def test_drawing_the_page_again_does_not_finish_a_check(self):
        out = self.run_page("""
            const [answer, reply] = later();
            answers = { "/jobs/check": [() => answer], "/jobs": [made] };
            scheduleCheck(); target = "target "; scheduleCheck();
            out.tone = $("dock-status").tone;
            const first = press(), second = press();
            reply(drops); await first; await second;
            out.sentBeforeConfirming = sent().length; out.checks = calls.length;
            await press(); out.sent = sent().map((body) => body.checkoutToken);
        """)
        self.assertEqual(out, {"tone": "busy", "sentBeforeConfirming": 0, "checks": 1, "sent": ["T1"]})

    def test_late_answer_for_other_content_is_not_used(self):
        out = self.run_page("""
            const [old, replyOld] = later();
            answers = { "/jobs/check": [() => old, async () => drops], "/jobs": [made] };
            scheduleCheck(); const first = press();
            target = "other"; scheduleCheck(); await build.check.run();
            replyOld(fine); await first;
            out.tone = $("dock-status").tone; out.sent = sent().length;
        """)
        self.assertEqual(out, {"tone": "warn", "sent": 0})

    def test_changed_files_ask_again_with_the_new_list(self):
        out = self.run_page("""
            answers = { "/jobs/check": [async () => drops, async () => ({ ...drops, checkoutToken: "T2" })],
                        "/jobs": [fail(409, "CHECKOUT_CONFIRM_REQUIRED"), made] };
            await press(); out.refused = await press();
            await press(); await press();
            out.tokens = sent().map((body) => body.checkoutToken);
            out.ids = new Set(sent().map((body) => body.requestId)).size;
        """)
        self.assertEqual(out, {"refused": "error CHECKOUT_CONFIRM_REQUIRED", "tokens": ["T1", "T2"], "ids": 2})

    def test_failed_check_does_not_submit(self):
        out = self.run_page("""
            answers = { "/jobs/check": [fail(400)], "/jobs": [made] };
            await press(); out.sent = sent().length; out.disabled = $("start-build").disabled;
        """)
        self.assertEqual(out, {"sent": 0, "disabled": True})

    def test_lost_answer_keeps_its_id_across_a_reload(self):
        out = self.run_page("""
            const lost = () => Promise.reject(new TypeError("Failed to fetch"));
            answers = { "/jobs/check": [async () => fine], "/jobs": [lost, fail(500), made] };
            await press(); out.kept = JSON.stringify(stored);
            load(); await press();
            load(); await press(); out.cleared = Object.keys(stored).length;
            await press();
            target = "other"; await press();
            const ids = sent().map((body) => body.requestId);
            out.same = new Set(ids.slice(0, 3)).size; out.all = new Set(ids).size;
        """)
        self.assertNotIn("sample", out.pop("kept"))
        self.assertEqual(out, {"same": 1, "all": 3, "cleared": 0})


if __name__ == "__main__":
    unittest.main()
