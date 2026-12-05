"""The monthly data release's quality gate (ml/gate.py): when a table ships and when it stops."""
import importlib.util
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

_SPEC = importlib.util.spec_from_file_location(
    "steamtrain_ml_gate", Path(__file__).resolve().parent.parent / "ml" / "gate.py")
gate = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(gate)


def result(ons, table_hits, rule_hits):
    """A `table_eval.json` body with the given counts."""
    return {"equal_coverage_vs_autotune": {
        "ons": ons, "model_precision": table_hits / ons, "baseline_precision": rule_hits / ons}}


class Outcome(unittest.TestCase):
    def test_more_hits_than_the_rule_is_a_win(self):
        verdict, numbers = gate.outcome(result(313, 123, 117), min_ons=100)
        self.assertEqual(verdict, "win")
        self.assertEqual((numbers["table_hits"], numbers["rule_hits"]), (123, 117))

    def test_fewer_hits_is_a_loss_and_equal_hits_a_tie(self):
        self.assertEqual(gate.outcome(result(313, 110, 117), 100)[0], "loss")
        self.assertEqual(gate.outcome(result(313, 117, 117), 100)[0], "tie")

    def test_too_few_suggestions_is_inconclusive_whatever_the_score(self):
        self.assertEqual(gate.outcome(result(99, 1, 90), 100)[0], "inconclusive")
        self.assertEqual(gate.outcome(result(100, 1, 90), 100)[0], "loss")


class Decide(unittest.TestCase):
    def test_a_loss_on_one_window_still_releases(self):
        self.assertTrue(gate.decide({"reference": "win", "newest": "loss"}))
        self.assertTrue(gate.decide({"reference": "loss", "newest": "tie"}))

    def test_losing_every_comparable_window_stops_the_release(self):
        self.assertFalse(gate.decide({"reference": "loss", "newest": "loss"}))
        self.assertFalse(gate.decide({"reference": "loss", "newest": "inconclusive"}))

    def test_no_comparable_window_stops_the_release(self):
        self.assertFalse(gate.decide({"reference": "inconclusive", "newest": "inconclusive"}))
        self.assertFalse(gate.decide({}))


class Main(unittest.TestCase):
    def run_gate(self, windows):
        with tempfile.TemporaryDirectory() as tmp:
            args = []
            for name, body in windows.items():
                path = Path(tmp) / f"{name}.json"
                path.write_text(json.dumps(body))
                args.append(f"{name}={path}")
            notes = Path(tmp) / "notes.md"
            out = io.StringIO()
            argv, sys.argv = sys.argv, ["gate.py", *args, "--notes", str(notes)]
            try:
                with redirect_stdout(out):
                    code = gate.main()
            finally:
                sys.argv = argv
            return code, out.getvalue(), notes.read_text()

    def test_a_release_writes_the_table_into_the_notes(self):
        code, out, notes = self.run_gate({"reference": result(1488, 545, 508),
                                          "newest": result(313, 110, 117)})
        self.assertEqual(code, 0)
        self.assertIn("| reference | win | 1488 | 545 (0.366) | 508 (0.341) |", notes)
        self.assertIn("| newest | loss | 313 |", notes)
        self.assertIn("::warning::the table lost to proton-autotune on the newest window", out)
        self.assertNotIn("::error::", out)

    def test_a_stopped_release_exits_1_with_an_error_line(self):
        code, out, _ = self.run_gate({"reference": result(1488, 500, 508),
                                      "newest": result(313, 110, 117)})
        self.assertEqual(code, 1)
        self.assertIn("::error::the table lost to proton-autotune on every comparable window", out)


if __name__ == "__main__":
    unittest.main()
