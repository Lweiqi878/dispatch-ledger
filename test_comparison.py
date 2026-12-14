"""Recheck the walkthrough and guard against spurious cross-capture matches."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from dispatch_ledger import analyse, compare_threads, read_trace
from test_dispatch_ledger import row


HERE = Path(__file__).resolve().parent
BASE = HERE / "demo" / "synthetic-baseline.trace.txt"
CURRENT = HERE / "demo" / "synthetic-two-core.trace.txt"


def cli(*args):
    return subprocess.run([sys.executable, HERE / "dispatch_ledger.py", *args],
                          capture_output=True, text=True, encoding="utf-8", check=False)


def pair(left, right, minimum=1):
    before, after = {}, {}
    a = analyse(read_trace(left), top=0, thread_stats=before)
    b = analyse(read_trace(right), top=0, thread_stats=after)
    return compare_threads(before, after, a, b, minimum)


class ComparisonTests(unittest.TestCase):
    def setUp(self):
        self.base = ["TRACE_CYCLES_PER_SEC:: 100000000", row("THREADY", 200), row("THRUNNING", 300)]

    def test_hidden_regression_and_source_evidence_survive_top_one(self):
        proc = cli(CURRENT, "--baseline", BASE, "--compare-threads", "--min-samples", "20",
                   "--top", "1", "--max-p95-regression-us", "10")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        report = json.loads(proc.stdout)
        self.assertEqual(len(report["waits"]), 1)
        self.assertEqual(report["comparison"]["delta_us"], 4)
        suspect, *others = report["comparison"]["threads"]
        self.assertEqual((suspect["pid"], suspect["tid"], suspect["delta_us"]), (408, 2, 161))
        self.assertEqual([r["delta_us"] for r in others], [0, 0, None])
        self.assertEqual(others[-1]["status"], "clock_scope")
        for side, src, expected in (("baseline", BASE, 26), ("candidate", CURRENT, 187)):
            proof = suspect[side]
            lines = src.read_text(encoding="utf-8").splitlines()
            ready = lines[proof["ready_line"] - 1]
            run = lines[proof["run_line"] - 1]
            self.assertIn("THREADY", ready)
            self.assertIn("THRUNNING", run)
            self.assertTrue(all("pid:408 tid:2" in s for s in (ready, run)))
            cycles = int(run.split()[0][2:], 16) - int(ready.split()[0][2:], 16)
            self.assertEqual(cycles, expected * 100)
            self.assertEqual(proof["p95_us"], expected)
        self.assertEqual([suspect["candidate"][k] for k in ("ready_line", "run_line")], [120, 123])

    def test_calibration_and_floor_apply_on_both_sides(self):
        other = ["TRACE_CYCLES_PER_SEC:: 200000000", row("THREADY", 1), row("THRUNNING", 201)]
        self.assertEqual(pair(self.base, other)[0]["delta_us"], 0)
        doubled = other + [row("THREADY", 302), row("THRUNNING", 702)]
        for a, b in ((self.base, doubled), (doubled, self.base)):
            result = pair(a, b, minimum=2)[0]
            self.assertEqual(result["status"], "too_few")
            self.assertIsNone(result["delta_us"])
        self.assertEqual(pair(self.base, other[1:])[0]["status"], "uncalibrated")

    def test_unpaired_and_malformed_rows_do_not_generate_a_change(self):
        incomplete = [row("THREADY", 21)]
        self.assertEqual(pair(self.base, incomplete)[0]["status"], "no_pairs")
        others = [row("THREADY", 2, tid=9), row("THRUNNING", 5, tid=9)]
        self.assertEqual([x["status"] for x in pair(self.base, others)], ["baseline_only", "candidate_only"])
        malformed = self.base + ["t:0x09 CPU:0 THREAD :THREADY pid:33"]
        result = pair(self.base, malformed)[0]
        self.assertEqual(result["status"], "malformed")
        self.assertIsNone(result["delta_us"])

    def test_probe_and_scoped_inputs_reject_matching_by_numeric_id(self):
        for args in ((), ("--baseline", BASE, "--thread", "408:2"),
                     ("--baseline", BASE, "--baseline-probe-window", "idle")):
            self.assertEqual(cli(CURRENT, "--compare-threads", *args).returncode, 2)

    def test_too_few_waits_never_produce_a_successful_gate(self):
        with tempfile.TemporaryDirectory() as temp:
            small = Path(temp, "short.trace.txt")
            small.write_text("\n".join(self.base), encoding="utf-8")
            for a, b in ((small, BASE), (BASE, small)):
                result = cli(a, "--baseline", b, "--min-samples", "2", "--max-p95-regression-us", "999")
                self.assertEqual(result.returncode, 2)
                report = json.loads(result.stdout)
                self.assertFalse(report["sample_requirement"]["met"])
                self.assertEqual(report["comparison"]["status"], "indeterminate")
            for extra in ([], ["--budget-us", "1000"]):
                self.assertEqual(cli(small, "--min-samples", "2", *extra).returncode, 2)

    def test_sample_floor_includes_equality_and_preserves_prior_api(self):
        result = cli(CURRENT, "--thread", "408:2", "--baseline", BASE, "--min-samples", "32",
                     "--max-p95-regression-us", "10")
        self.assertEqual(result.returncode, 1)
        self.assertTrue(json.loads(result.stdout)["sample_requirement"]["met"])
        old = json.loads(cli(CURRENT, "--baseline", BASE, "--budget-us", "80",
                             "--max-p95-regression-us", "1").stdout)
        self.assertEqual(old, json.loads((HERE / "demo" / "synthetic-report.json").read_text("utf-8")))
