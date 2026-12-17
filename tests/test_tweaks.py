import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from build_runner import jobs, paramsets, recipes
from build_runner.paths import ToolError


TABLE = paramsets.parse(b"flag,desc,default\n-r,Release,true\n-tpm,TPM,false\n", "sample.csv", "sample")


class TweakTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.workspace = {"id": "w1", "name": "W", "path": str(self.root)}
        self.recipe = {"name": "R", "steps": [
            {"name": "Clean", "argv": ["python", "build.py", "clean"]},
            {"name": "Off", "argv": ["skip.exe"], "enabled": False},
            {"name": "Build", "argv": ["python", "build.py", "-p", "Pkg.dsc", "-label", "nightly"], "useParams": True},
        ]}

    def tearDown(self):
        self.temp.cleanup()

    def argv(self, tweaks, **kw):
        plan = recipes.prepare(self.workspace, self.recipe, table=TABLE, tweaks=tweaks, **kw)
        return [step["argv"] for step in plan["steps"]]

    def test_no_tweaks_keeps_recipe(self):
        self.assertEqual(self.argv(None), [["python", "build.py", "clean"],
                                           ["python", "build.py", "-p", "Pkg.dsc", "-label", "nightly", "-r"]])

    def test_remove_and_add_use_enabled_step_index(self):
        result = self.argv([{"step": 1, "remove": [4, 5], "add": ["-sb", "-fast"]},
                            {"step": 0, "remove": [2]}])
        self.assertEqual(result, [["python", "build.py"],
                                  ["python", "build.py", "-p", "Pkg.dsc", "-r", "-sb", "-fast"]])

    def test_param_overrides_still_apply_with_tweaks(self):
        result = self.argv([{"step": 1, "add": ["-x"]}], overrides={"r": False, "tpm": True})
        self.assertEqual(result[1], ["python", "build.py", "-p", "Pkg.dsc", "-label", "nightly", "-tpm", "-x"])

    def test_empty_preset_means_table_defaults(self):
        table = {**TABLE, "presets": {"with-tpm": {"tpm": True}}}
        self.recipe["steps"][2]["preset"] = "with-tpm"

        def last(preset):
            return recipes.prepare(self.workspace, self.recipe, preset, table=table)["steps"][1]["argv"][6:]
        self.assertEqual(last(None), ["-r", "-tpm"])
        self.assertEqual(last(""), ["-r"])
        self.assertEqual(last("with-tpm"), ["-r", "-tpm"])

    def test_executable_and_unknown_positions_are_rejected(self):
        for tweaks in ([{"step": 0, "remove": [0]}], [{"step": 0, "remove": [9]}], [{"step": 5, "add": ["-x"]}],
                       [{"step": 0, "add": [""]}], [{"step": "0"}], {"step": 0}):
            with self.subTest(tweaks=tweaks), self.assertRaises(ToolError) as caught:
                self.argv(tweaks)
            self.assertEqual(caught.exception.code, "INVALID_TWEAKS")

    def test_artifact_dest_overrides_every_rule(self):
        rules = {"name": "A", "rules": [{"dest": "a"}, {"dest": "b"}]}
        recipe = {**self.recipe, "artifacts": "A"}
        with patch.object(recipes, "get_recipe", return_value=recipe), \
                patch.object(jobs.artifacts, "load", return_value=rules), \
                patch.object(jobs.paramsets, "load", return_value=TABLE), \
                patch.object(jobs, "list_jobs", return_value=[]), \
                patch.object(jobs.workspaces, "git_state",
                             return_value={"branch": None, "commit": None, "gitCommonDir": None}):
            rows, _ = jobs.start_many(self.root, [self.workspace], "R", dry_run=True,
                                      tweaks=[{"step": 1, "add": ["-x"]}], artifact_dest=r"D:\Out\{date}")
        self.assertEqual(rows[0]["argvPreview"][1][-1], "-x")
        self.assertEqual(rows[0]["stepNames"], ["Clean", "Build"])
        self.assertEqual(rows[0]["tweaks"], [{"step": 1, "add": ["-x"]}])   # kept for the Job's 「這次調整」
        self.assertEqual(rows[0]["artifactDest"], r"D:\Out\{date}")
        self.assertEqual(rules["rules"][0]["dest"], "a")   # the saved rule set is not modified

    def test_blank_artifact_dest_is_rejected(self):
        with patch.object(recipes, "get_recipe", return_value=self.recipe), \
                patch.object(jobs.paramsets, "load", return_value=TABLE), \
                self.assertRaises(ToolError) as caught:
            jobs.start_many(self.root, [self.workspace], "R", dry_run=True, artifact_dest="  ")
        self.assertEqual(caught.exception.code, "INVALID_ARTIFACT_DEST")


if __name__ == "__main__":
    unittest.main()
