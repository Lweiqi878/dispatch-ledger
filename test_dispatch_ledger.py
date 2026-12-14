from decimal import Decimal
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from dispatch_ledger import analyse, compare, load_trace, read_trace


def row(state, cycles, cpu=0, pid=380, tid=4):
    return f"t:0x{cycles:016x} CPU:{cpu:02} THREAD  :{state:<18} pid:{pid} tid:{tid}"


def marker(phase, scenario, cycles, cpu=0, pid=380, tid=4):
    return f't:0x{cycles:016x} CPU:{cpu:02} USREVENT        :EVENT:71 STR:"dispatch-ledger {phase} {scenario} {pid}:{tid}"'


class DispatchLedgerTests(unittest.TestCase):
    def setUp(self):
        self.header = "TRACE_CYCLES_PER_SEC:: 100000000"

    def test_precision_sorting_and_citations(self):
        first = 0x1FFFFFFFFFFFFF00
        source = [self.header, row("THRUNNING", first + 3125), row("THREADY", first)]
        result = analyse(read_trace(source), budget_us=Decimal("31.25"))
        self.assertEqual(result["maximum"], 31.25)
        self.assertEqual(result["budget_status"], "within_observed_budget")
        self.assertEqual(result["waits"][0]["ready_line"], 3)
        self.assertEqual(result["waits"][0]["run_line"], 2)
        self.assertEqual(result["waits"][0]["cycles"], "3125")

    def test_duplicate_ready_and_intervening_state(self):
        source = [self.header, row("THREADY", 20), row("THREADY", 50),
                  row("THRUNNING", 150), row("THREADY", 160), row("THRECEIVE", 170),
                  row("THRUNNING", 200), row("THREADY", 225)]
        result = analyse(read_trace(source))
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["maximum"], 1)
        self.assertEqual(result["coverage"]["ready_replaced"], 1)
        self.assertEqual(result["coverage"]["ready_interrupted"], 1)
        self.assertEqual(result["coverage"]["running_without_ready"], 1)
        self.assertEqual(result["coverage"]["ready_at_end"], 1)

    def test_migration_requires_synchronized_cpus(self):
        source = [self.header, row("THREADY", 100, cpu=1), row("THRUNNING", 200, cpu=0)]
        trace = read_trace(source)
        omitted = analyse(trace, budget_us=Decimal("5"))
        self.assertEqual(omitted["budget_status"], "indeterminate")
        self.assertEqual(omitted["coverage"]["multi_cpu_threads_skipped"], 1)
        paired = analyse(trace, synchronized_cpus=True)
        self.assertEqual(paired["waits"][0]["ready_cpu"], 1)
        self.assertEqual(paired["waits"][0]["run_cpu"], 0)

    def test_probe_detects_thread_and_keeps_only_complete_intervals_inside_marks(self):
        source = [
            self.header, row("THREADY", 20), marker("begin", "busy", 50), row("THRUNNING", 70),
            row("THREADY", 80, pid=65), row("THRUNNING", 200, pid=65),
            row("THREADY", 100), row("THRUNNING", 160), row("THREADY", 180),
            marker("end", "busy", 200), row("THRUNNING", 220),
        ]
        result = analyse(read_trace(source), probe_window="busy")
        self.assertEqual(result["selection"], [380, 4])
        self.assertEqual((result["count"], result["maximum"]), (1, 0.6))
        self.assertEqual([result["waits"][0][key] for key in ("ready_line", "run_line")], [7, 8])
        self.assertEqual([result["probe_window"][key]["line"] for key in ("begin", "end")], [3, 10])
        self.assertEqual(result["coverage"]["outside_probe_window"], 2)
        self.assertEqual(result["coverage"]["ready_at_end"], 1)
        self.assertEqual(result["coverage"]["running_without_ready"], 1)

    def test_ambiguous_incomplete_and_reversed_marks_are_rejected(self):
        paired = [marker("begin", "idle", 1), row("THREADY", 10), row("THRUNNING", 20), marker("end", "idle", 30)]
        duplicate = [marker("begin", "idle", 1, pid=65), marker("end", "idle", 30, pid=65)]
        trace = read_trace([self.header, *paired, *duplicate])
        with self.assertRaisesRegex(ValueError, "Several"):
            analyse(trace, probe_window="idle")
        self.assertEqual(analyse(trace, selected_thread=(380, 4), probe_window="idle")["count"], 1)
        with self.assertRaisesRegex(ValueError, "exactly one"):
            analyse(read_trace([self.header, *paired[:-1]]), probe_window="idle")
        with self.assertRaisesRegex(ValueError, "out of order"):
            analyse(read_trace([self.header, *paired[:-1], marker("end", "idle", 0)]), probe_window="idle")

    def test_probe_uses_verified_cpu_clock_scope(self):
        source = [
            self.header, marker("begin", "busy", 1), row("THREADY", 20, cpu=1),
            row("THRUNNING", 200), marker("end", "busy", 240),
        ]
        trace = read_trace(source)
        with self.assertRaisesRegex(ValueError, "crosses CPU clocks"):
            analyse(trace, probe_window="busy")
        self.assertEqual(analyse(trace, synchronized_cpus=True, probe_window="busy")["count"], 1)

    def test_scope_percentiles_and_display_limit(self):
        counts = [10, 500, 20, 90]
        source = [self.header]
        for i, cycles in enumerate(counts):
            source.extend((row("THREADY", 1000 * i), row("THRUNNING", 1000 * i + cycles)))
        source.extend((row("THREADY", 2, tid=9), row("THRUNNING", 10000, tid=9)))
        result = analyse(read_trace(source), selected_thread=(380, 4), budget_us=Decimal("0.9"), top=1)
        self.assertEqual((result["count"], result["p50"], result["p95"], result["maximum"]), (4, .2, 5.0, 5.0))
        self.assertEqual((result["breaches"], len(result["waits"])), (1, 1))

    def test_focused_load_preserves_citations_and_malformed_rows(self):
        wanted = (380, 4)
        source = [
            self.header, row("THREADY", 4, pid=180), marker("begin", "busy", 20),
            row("THREADY", 40), "t:0x0040 CPU:1 THREAD :THREADY pid:180",
            row("THRUNNING", 120), marker("end", "busy", 240),
        ]
        with tempfile.TemporaryDirectory() as work:
            path = Path(work, "capture.txt")
            path.write_text("\n".join(source), encoding="utf-8")
            full = load_trace(path)
            focused = load_trace(path, selected_thread=wanted)
            self.assertEqual(list(focused.threads), [wanted])
            arguments = {"selected_thread": wanted, "probe_window": "busy", "budget_us": Decimal("2")}
            self.assertEqual(analyse(focused, **arguments), analyse(full, **arguments))
            absent = load_trace(path, selected_thread=(550, 1))
            self.assertFalse(absent.threads)
            self.assertEqual(absent.malformed_rows, 1)
            path.write_text(self.header + "\n" + row("THREADY", 6, pid=180), encoding="utf-8")
            absent = load_trace(path, selected_thread=wanted)
            self.assertFalse(absent.threads)
            self.assertTrue(absent.has_thread_rows)
            path.write_text(self.header, encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "No QNX THREAD rows"):
                load_trace(path, selected_thread=wanted)

    def test_unusable_or_unclocked_input(self):
        source = [row("THREADY", 10), row("THRUNNING", 110)]
        trace = read_trace(source)
        self.assertEqual(analyse(trace)["units"], "cycles")
        with self.assertRaisesRegex(ValueError, "clock"):
            analyse(trace, budget_us=Decimal(1))
        incomplete = read_trace([self.header, *source, "t:0x00200 CPU:00 THREAD :THREADY"])
        result = analyse(incomplete, budget_us=Decimal("1"))
        self.assertEqual(result["coverage"]["malformed_thread_rows"], 1)
        self.assertEqual(result["budget_status"], "indeterminate")
        with self.assertRaisesRegex(ValueError, "disagrees"):
            analyse(incomplete, clock_hz=5000)

    def test_p95_comparison_calibrates_each_trace(self):
        baseline = analyse(read_trace([self.header, row("THREADY", 20), row("THRUNNING", 170)]))
        candidate = analyse(read_trace(["TRACE_CYCLES_PER_SEC:: 200000000", row("THREADY", 20), row("THRUNNING", 470)]))
        result = compare(baseline, candidate, Decimal("0.74999"))
        self.assertEqual(result["delta_us"], 0.75)
        self.assertEqual(result["status"], "regression")
        self.assertEqual(compare(baseline, candidate, Decimal("0.75"))["status"], "within_p95_limit")
        empty = analyse(read_trace([self.header, row("THRUNNING", 20)]))
        self.assertEqual(compare(empty, candidate, Decimal("0"))["status"], "indeterminate")

    def test_cli_preserves_original_and_reports_breaches(self):
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)
            capture = folder / "source.txt"
            capture.write_text("\n".join([self.header, row("THREADY", 1), row("THRUNNING", 501)]), encoding="utf-16")
            original = capture.read_bytes()
            script = str(Path(__file__).with_name("dispatch_ledger.py"))
            result = subprocess.run([sys.executable, script, str(capture), "--budget-us", "4"],
                                    capture_output=True, text=True, check=False)
            self.assertEqual(result.returncode, 1)
            self.assertIn('"budget_status": "exceeded"', result.stdout)
            refused = subprocess.run([sys.executable, script, str(capture), "--output", str(capture)],
                                     capture_output=True, text=True, check=False)
            self.assertEqual(refused.returncode, 2)
            self.assertEqual(capture.read_bytes(), original)

    def test_cli_compares_scoped_probes_with_different_processes(self):
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)
            for filename, scenario, pid, end in (("before.txt", "idle", 201, 210), ("after.txt", "busy", 202, 910)):
                capture = [self.header, marker("begin", scenario, 1, pid=pid), row("THREADY", 10, pid=pid),
                           row("THRUNNING", end, pid=pid), marker("end", scenario, 1000, pid=pid)]
                (folder / filename).write_text("\n".join(capture), encoding="utf-8")
            script = str(Path(__file__).with_name("dispatch_ledger.py"))
            result = subprocess.run(
                [sys.executable, script, str(folder / "after.txt"), "--probe-window", "busy",
                 "--baseline", str(folder / "before.txt"), "--baseline-probe-window", "idle",
                 "--max-p95-regression-us", "6"],
                capture_output=True, text=True, check=False,
            )
            self.assertEqual(result.returncode, 1, result.stderr)
            report = json.loads(result.stdout)
            self.assertEqual(report["selection"], [202, 4])
            self.assertEqual(report["comparison"]["baseline_selection"], [201, 4])
            self.assertEqual(report["comparison"]["baseline_probe_window"]["scenario"], "idle")
            self.assertEqual(report["comparison"]["delta_us"], 7.0)


if __name__ == "__main__":
    unittest.main()
