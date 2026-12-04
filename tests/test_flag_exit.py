from datetime import date
from pathlib import Path
import json
import subprocess
import sys
import tempfile
import unittest

from flag_exit import build_plan, load_history, scan


ROOT = Path(__file__).resolve().parents[1]
TODAY = date(2026, 12, 4)
ENVS = ["production", "staging"]


class FlagExitTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.scratch = Path(self.temp.name)
        self.history = load_history(ROOT / "demo/history.json", TODAY, ENVS)

    def test_demo(self):
        plan = build_plan(self.history, ROOT / "demo/app", TODAY, 14, 7)
        flags = {item["flag"]: item for item in plan["flags"]}
        self.assertEqual(flags["new_checkout"]["status"], "review_candidate")
        self.assertEqual(flags["new_checkout"]["source_references"],
                         [{"path": "checkout.py", "line": 5, "column": 8}])
        self.assertIs(flags["new_checkout"]["observed_value"], True)
        self.assertEqual(flags["legacy_invoice"]["status"], "no_static_references")
        self.assertIs(flags["legacy_invoice"]["observed_value"], False)
        self.assertEqual(flags["shipment_tracking"]["status"], "uncertain")
        self.assertIsNone(flags["shipment_tracking"]["observed_value"])

    def test_dynamic_source_blocks_all_clearance(self):
        plan = build_plan(self.history, ROOT / "demo/dynamic", TODAY, 14, 7)
        self.assertEqual(plan["unresolved_source_references"][0]["line"], 11)
        self.assertTrue(all(item["status"] == "uncertain" for item in plan["flags"]))

    def test_ast_avoids_string_and_comment_false_positives(self):
        (self.scratch / "app.py").write_text(
            """# feature_flags.enabled("example")
text = 'feature_flags.enabled("another")'
value = feature_flags.enabled(
    "real"
)
""")
        refs, uncertain, errors, count = scan(self.scratch)
        self.assertEqual(refs, {"real": [{"path": "app.py", "line": 3, "column": 9}]})
        self.assertEqual((uncertain, errors, count), ([], [], 1))

    def test_imports_wrappers_and_kwargs_are_uncertain(self):
        (self.scratch / "app.py").write_text(
            """import feature_flags as flags
from feature_flags import enabled
enabled_copy = feature_flags.enabled
feature_flags.enabled(name="unexpected")
""")
        refs, uncertain, errors, _ = scan(self.scratch)
        self.assertEqual([loc["line"] for loc in uncertain], [1, 2, 3, 4])
        self.assertFalse(refs or errors)

    def test_missing_environment_blocks_candidate(self):
        self.history["staging"] = []
        plan = build_plan(self.history, ROOT / "demo/app", TODAY, 14, 7)
        flag = next(item for item in plan["flags"] if item["flag"] == "new_checkout")
        self.assertIn("staging: no snapshot at or before stability cutoff", flag["reasons"])

    def test_stale_latest_snapshot_blocks_candidate(self):
        self.history["staging"] = self.history["staging"][:1]
        plan = build_plan(self.history, ROOT / "demo/app", TODAY, 14, 7)
        flag = next(item for item in plan["flags"] if item["flag"] == "new_checkout")
        self.assertIn("staging: gap exceeds 7 days", flag["reasons"])

    def test_missing_flag_is_not_false(self):
        self.history["production"][1][1].pop("legacy_invoice")
        plan = build_plan(self.history, ROOT / "demo/app", TODAY, 14, 7)
        flag = next(item for item in plan["flags"] if item["flag"] == "legacy_invoice")
        self.assertEqual(flag["status"], "uncertain")
        self.assertIsNone(flag["history"]["production"][1]["value"])

    def test_invalid_histories_are_rejected(self):
        path = self.scratch / "input.json"
        cases = [
            ('[{"date":"2026-12-01","environment":"staging","flags":{"x":true,"x":false}}]', "duplicate JSON key"),
            ('[{"date":"2026-12-01","environment":"staging","flags":{"x":1}}]', "boolean"),
            ('[{"date":"2026-12-05","environment":"staging","flags":{"x":true}}]', "future"),
            ('[{"date":"2026-12-01","environment":"other","flags":{"x":true}}]', "unexpected environment"),
            ('[{"date":"2026-12-01","environment":"staging","flags":{}},{"date":"2026-12-01","environment":"staging","flags":{}}]', "duplicate snapshot"),
        ]
        for payload, message in cases:
            with self.subTest(message=message):
                path.write_text(payload)
                with self.assertRaisesRegex(ValueError, message):
                    load_history(path, TODAY, ENVS)

    def test_cli_reports_parse_errors_without_writing_to_source(self):
        path = self.scratch / "incomplete.py"
        before = b"def unfinished(\n"
        path.write_bytes(before)
        result = subprocess.run(
            [sys.executable, str(ROOT / "flag_exit.py"), str(ROOT / "demo/history.json"),
             str(self.scratch), "--environment", "production", "--environment", "staging",
             "--as-of", TODAY.isoformat()],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(result.returncode, 1, result.stderr)
        plan = json.loads(result.stdout)
        self.assertEqual(plan["scan_errors"][0]["path"], "incomplete.py")
        self.assertTrue(all("source scan incomplete" in item["reasons"] for item in plan["flags"]))
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(list(self.scratch.iterdir()), [path])


if __name__ == "__main__":
    unittest.main()
