"""紀錄頁的 Job 清單分組（用 Node 跑 app.js 裡的函式）。"""

from pathlib import Path
import json
import re
import shutil
import subprocess
import unittest

APP = (Path(__file__).resolve().parents[1] / "ui" / "app.js").read_text(encoding="utf-8")

SCRIPT = """
const activeStates = new Set(["queued", "running"]);
const at = (daysAgo, hour) => {
  const day = new Date();
  return new Date(day.getFullYear(), day.getMonth(), day.getDate() - daysAgo, hour).toISOString();
};
const show = (rows) => groupJobs(rows).map(([label, items]) => [label, items.map((row) => row.id)]);
"""


@unittest.skipUnless(shutil.which("node"), "需要 Node 才能執行 app.js 的函式")
class JobGroupTests(unittest.TestCase):
    def groups(self, rows):
        source = ""
        for name in ("dayLabel", "groupJobs"):
            found = re.search(rf"^function {name}\(.*?^\}}", APP, re.M | re.S)
            self.assertIsNotNone(found, f"app.js 沒有 {name}")
            source += found[0] + "\n"
        out = subprocess.run(["node", "-e", source + SCRIPT + f"console.log(JSON.stringify(show({rows})));"],
                             capture_output=True, text=True, encoding="utf-8", timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout)

    def test_finished_job_between_active_jobs_does_not_split_the_active_group(self):
        # /api/jobs is newest first: the job queued in the middle failed while the others still run.
        self.assertEqual(self.groups("""[
            { id: "queued", state: "queued", queuedAt: at(0, 12) },
            { id: "failed", state: "failed", queuedAt: at(0, 11), endedAt: at(0, 12) },
            { id: "running", state: "running", queuedAt: at(0, 10) },
        ]"""), [["執行與排隊", ["queued", "running"]], ["今天", ["failed"]]])

    def test_finished_jobs_are_grouped_once_per_day_by_end_time(self):
        # The oldest job in the queue ran past midnight and ended last.
        self.assertEqual(self.groups("""[
            { id: "short", state: "success", queuedAt: at(1, 22), endedAt: at(1, 23) },
            { id: "long", state: "success", queuedAt: at(1, 21), endedAt: at(0, 0) },
            { id: "early", state: "failed", queuedAt: at(1, 9), endedAt: at(1, 10) },
        ]"""), [["今天", ["long"]], ["昨天", ["short", "early"]]])


if __name__ == "__main__":
    unittest.main()
