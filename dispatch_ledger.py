"""Measure observable ready-to-running intervals in QNX traceprinter exports."""

from __future__ import annotations

import argparse
from collections import defaultdict
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from fractions import Fraction
import io
import json
from pathlib import Path
import re
import sys
import tempfile
from typing import Iterable


TRACE_THREAD = re.compile(r"^\s*t:.*\bCPU:\s*\d+\s+THREAD\s*:", re.IGNORECASE)
EVENT = re.compile(
    r"^\s*t:0x([0-9a-f]{1,16})\s+CPU:\s*(\d+)\s+THREAD\s*:\s*(TH[A-Z_]+)\b(.*)$",
    re.IGNORECASE | re.ASCII,
)
FIELD = re.compile(r"(?:^|\s)(pid|tid):\s*(\d+)\b", re.IGNORECASE | re.ASCII)
FREQUENCY = re.compile(r"^\s*TRACE_CYCLES_PER_SEC::\s*(\d+)\s*$")
PROBE_MARKER = re.compile(
    r'^\s*t:0x([0-9a-f]{1,16})\s+CPU:\s*(\d+)\s+USREVENT\s*:\s*EVENT:\s*71\s+'
    r'STR:\s*"dispatch-ledger (begin|end) (idle|busy) (\d+):(\d+)"\s*$',
    re.IGNORECASE | re.ASCII,
)


@dataclass(frozen=True, slots=True)
class Event:
    cycle: int
    line: int
    cpu: int
    state: str

    @property
    def position(self) -> tuple[int, int]:
        return self.cycle, self.line


@dataclass(slots=True)
class Trace:
    threads: dict[tuple[int, int], list[Event]]
    clock_hz: int | None
    malformed_rows: int
    declared_synthetic: bool
    probe_markers: dict[tuple[str, int, int], list[Event]] = field(default_factory=dict)
    has_thread_rows: bool = False


def read_trace(lines: Iterable[str], *, selected_thread: tuple[int, int] | None = None) -> Trace:
    threads = defaultdict(list)
    probe_markers = defaultdict(list)
    clock_hz = None
    malformed_rows = 0
    declared_synthetic = False
    has_thread_rows = False
    for number, line in enumerate(lines, start=1):
        if number == 1:
            declared_synthetic = line.startswith("SYNTHETIC ")
        frequency = FREQUENCY.match(line)
        if frequency:
            reported_hz = int(frequency[1])
            if reported_hz <= 0 or (clock_hz is not None and clock_hz != reported_hz):
                raise ValueError("Trace has invalid or inconsistent cycle frequencies.")
            clock_hz = reported_hz
        if "dispatch-ledger " in line:
            marker = PROBE_MARKER.match(line)
            if marker is not None:
                stamp, cpu, state, scenario, pid, tid = marker.groups()
                probe_markers[scenario.lower(), int(pid), int(tid)].append(
                    Event(int(stamp, 16), number, int(cpu), state.lower())
                )
        event = EVENT.match(line)
        if event is None:
            if TRACE_THREAD.match(line):
                malformed_rows += 1
            continue
        stamp, cpu, state, payload = event.groups()
        fields = {key.lower(): int(value) for key, value in FIELD.findall(payload)}
        if "pid" not in fields or "tid" not in fields:
            malformed_rows += 1
            continue
        has_thread_rows = True
        thread = fields["pid"], fields["tid"]
        if selected_thread is None or thread == selected_thread:
            threads[thread].append(Event(int(stamp, 16), number, int(cpu), state.upper()))
    return Trace(dict(threads), clock_hz, malformed_rows, declared_synthetic, dict(probe_markers), has_thread_rows)


def probe_bounds(
    trace: Trace, scenario: str, thread: tuple[int, int] | None,
) -> tuple[tuple[int, int], Event, Event]:
    matching = [
        ((pid, tid), events) for (name, pid, tid), events in trace.probe_markers.items()
        if name == scenario and (thread is None or thread == (pid, tid))
    ]
    if not matching:
        raise ValueError(f"No dispatch-ledger markers found for the {scenario} probe.")
    if len(matching) > 1:
        raise ValueError(f"Several {scenario} probes were found. Select the intended PID:TID with --thread.")
    thread, events = matching[0]
    states = {event.state: event for event in events}
    if len(events) != 2 or set(states) != {"begin", "end"}:
        raise ValueError(f"The {scenario} probe needs exactly one begin marker and one end marker.")
    begin, end = states["begin"], states["end"]
    if begin.position >= end.position:
        raise ValueError(f"The {scenario} probe markers appear out of order.")
    return thread, begin, end


def duration(cycles: int, clock_hz: int | None) -> int | float:
    if clock_hz is None:
        return cycles
    return float(Fraction(cycles * 1_000_000, clock_hz))


def thread_percentiles(events, observed, frequency, unsynced):
    """Keep one measured p95 pair per thread, including pairs beyond the HTML row limit."""
    groups = defaultdict(list)
    for record in observed:  # already sorted longest first, including deterministic ties
        groups[record[1], record[2]].append(record)
    result = {}
    for key, timeline in events.items():
        group = groups.get(key, ())
        n = len(group)
        if not n:
            reason = "clock_scope" if unsynced and len({e.cpu for e in timeline}) > 1 else "no_pairs"
            result[key] = {"count": 0, "reason": reason}
            continue
        cycles, _, _, ready, running = group[n - (95 * n + 99) // 100]
        result[key] = {
            "count": n, "p95_cycles": str(cycles),
            "p95_us": duration(cycles, frequency) if frequency else None,
            "ready_line": ready.line, "run_line": running.line,
            "ready_cpu": ready.cpu, "run_cpu": running.cpu,
        }
    return result


def compare_threads(before, after, baseline, candidate, minimum):
    """Descriptive matches only. The caller confirms identities before applying a CI limit."""
    records = []
    for pid, tid in sorted(before.keys() | after.keys()):
        left, right = before.get((pid, tid)), after.get((pid, tid))
        difference = None
        if left is None or right is None:
            status = "candidate_only" if left is None else "baseline_only"
        elif any(run["coverage"]["malformed_thread_rows"] for run in (baseline, candidate)):
            status = "malformed"
        elif left.get("reason") or right.get("reason"):
            status = left.get("reason") or right["reason"]
        elif min(left["count"], right["count"]) < minimum:
            status = "too_few"
        elif not baseline["clock_hz"] or not candidate["clock_hz"]:
            status = "uncalibrated"
        else:
            status = "measured"
            seconds = (Fraction(int(right["p95_cycles"]), candidate["clock_hz"])
                       - Fraction(int(left["p95_cycles"]), baseline["clock_hz"]))
            difference = float(seconds * 1_000_000)
        records.append({"pid": pid, "tid": tid, "baseline": left, "candidate": right,
                        "delta_us": difference, "status": status})
    return sorted(records, key=lambda item: (item["delta_us"] is None, -(item["delta_us"] or 0)))


def analyse(
    trace: Trace,
    *,
    selected_thread: tuple[int, int] | None = None,
    probe_window: str | None = None,
    synchronized_cpus: bool = False,
    clock_hz: int | None = None,
    budget_us: Decimal | None = None,
    top: int = 200,
    thread_stats: dict | None = None,
    minimum: int = 1,
) -> dict:
    if clock_hz is not None and trace.clock_hz not in (None, clock_hz):
        raise ValueError("The supplied frequency disagrees with the trace header.")
    clock_hz = clock_hz or trace.clock_hz
    if budget_us is not None and clock_hz is None:
        raise ValueError("A microsecond budget requires a trace clock frequency.")

    threads = trace.threads
    window = None
    outside_window = 0
    if probe_window is not None:
        selected_thread, begin, end = probe_bounds(trace, probe_window, selected_thread)
        events = trace.threads.get(selected_thread, [])
        if not synchronized_cpus and (end.cpu != begin.cpu or any(event.cpu != begin.cpu for event in events)):
            raise ValueError("The probe crosses CPU clocks. Use a pinned capture or verify synchronization.")
        in_window = [event for event in events if begin.position < event.position < end.position]
        threads = {selected_thread: in_window}
        outside_window = len(events) - len(in_window)
        window = {
            "scenario": probe_window,
            "begin": {"line": begin.line, "cycle": f"0x{begin.cycle:x}", "cpu": begin.cpu},
            "end": {"line": end.line, "cycle": f"0x{end.cycle:x}", "cpu": end.cpu},
        }

    counts = dict.fromkeys([
        "threads", "thread_events", "multi_cpu_threads_skipped", "running_without_ready",
        "ready_replaced", "ready_interrupted", "ready_at_end", "malformed_thread_rows",
    ], 0)
    counts["malformed_thread_rows"] = trace.malformed_rows
    if window is not None:
        counts["outside_probe_window"] = outside_window
    observed = []
    for (pid, tid), events in threads.items():
        if selected_thread is not None and (pid, tid) != selected_thread:
            continue
        counts["threads"] += 1
        counts["thread_events"] += len(events)
        if not synchronized_cpus and len({event.cpu for event in events}) > 1:
            counts["multi_cpu_threads_skipped"] += 1
            continue

        ready = None
        for event in sorted(events, key=lambda item: item.position):
            if event.state == "THREADY":
                if ready is not None:
                    counts["ready_replaced"] += 1
                ready = event
            elif event.state == "THRUNNING":
                if ready is None:
                    counts["running_without_ready"] += 1
                else:
                    observed.append((event.cycle - ready.cycle, pid, tid, ready, event))
                ready = None
            elif ready is not None:
                counts["ready_interrupted"] += 1
                ready = None
        if ready is not None:
            counts["ready_at_end"] += 1

    observed.sort(key=lambda row: (-row[0], row[3].line))
    if thread_stats is not None:
        thread_stats.update(thread_percentiles(threads, observed, clock_hz, not synchronized_cpus))
    n = len(observed)
    p95_cycles = observed[n - (95 * n + 99) // 100][0] if n else None
    breach_count = None
    status = "no_budget"
    violations = [None] * n
    if budget_us is not None:
        violations = [Fraction(cycles * 1_000_000, clock_hz) > budget_us for cycles, *_ in observed]
        breach_count = sum(violations)
        if trace.malformed_rows or n < minimum:
            status = "indeterminate"
        else:
            status = "exceeded" if breach_count else "within_observed_budget"

    return {
        "schema": 1,
        "declared_synthetic": trace.declared_synthetic,
        "clock_hz": clock_hz,
        "units": "us" if clock_hz is not None else "cycles",
        "selection": list(selected_thread) if selected_thread is not None else None,
        "probe_window": window,
        "synchronized_cpus": synchronized_cpus,
        "count": n,
        "p50": duration(observed[n - (n + 1) // 2][0], clock_hz) if n else None,
        "p95": duration(p95_cycles, clock_hz) if p95_cycles is not None else None,
        "p95_cycles": str(p95_cycles) if p95_cycles is not None else None,
        "maximum": duration(observed[0][0], clock_hz) if n else None,
        "budget_us": str(budget_us) if budget_us is not None else None,
        "breaches": breach_count,
        "budget_status": status,
        "coverage": counts,
        "waits": [
            {
                "pid": pid, "tid": tid, "wait": duration(cycles, clock_hz), "cycles": str(cycles),
                "ready_cycle": f"0x{ready.cycle:x}", "run_cycle": f"0x{running.cycle:x}",
                "ready_line": ready.line, "run_line": running.line,
                "ready_cpu": ready.cpu, "run_cpu": running.cpu,
                "over_budget": over_budget,
            }
            for (cycles, pid, tid, ready, running), over_budget in zip(observed[:top], violations)
        ],
    }


def compare(baseline: dict, candidate: dict, max_regression_us: Decimal | None, minimum: int = 1) -> dict:
    comparable = all(run["clock_hz"] and run["count"] >= minimum and not run["coverage"]["malformed_thread_rows"]
                     for run in (baseline, candidate))
    delta = None
    status = "indeterminate"
    if comparable:
        baseline_time = Fraction(int(baseline["p95_cycles"]) * 1_000_000, baseline["clock_hz"])
        candidate_time = Fraction(int(candidate["p95_cycles"]) * 1_000_000, candidate["clock_hz"])
        delta = candidate_time - baseline_time
        status = "measured"
        if max_regression_us is not None:
            status = "regression" if delta > max_regression_us else "within_p95_limit"
    return {
        "baseline_selection": baseline["selection"],
        "baseline_probe_window": baseline.get("probe_window"),
        "baseline_count": baseline["count"],
        "baseline_synthetic": baseline["declared_synthetic"],
        "baseline_p95_us": baseline["p95"] if baseline["clock_hz"] else None,
        "candidate_p95_us": candidate["p95"] if candidate["clock_hz"] else None,
        "delta_us": float(delta) if delta is not None else None,
        "max_regression_us": str(max_regression_us) if max_regression_us is not None else None,
        "status": status,
    }


def load_trace(path: Path, *, selected_thread: tuple[int, int] | None = None) -> Trace:
    with path.open("rb") as raw:
        encoding = "utf-16" if raw.peek(2).startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig"
        with io.TextIOWrapper(raw, encoding=encoding) as stream:
            trace = read_trace(stream, selected_thread=selected_thread)
    if not trace.has_thread_rows and not trace.malformed_rows:
        raise ValueError("No QNX THREAD rows found. Export the trace with traceprinter -n.")
    return trace


def write_report(path: Path, content: str) -> None:
    temp = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, mode="w", encoding="utf-8", newline="\n") as stream:
            temp = Path(stream.name)
            stream.write(content)
        temp.replace(path)
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)


def positive_int(value: str) -> int:
    try:
        number = int(value)
    except ValueError as error:
        raise argparse.ArgumentTypeError("expected a positive integer") from error
    if number <= 0:
        raise argparse.ArgumentTypeError("expected a positive integer")
    return number


def parse_budget(value: str) -> Decimal:
    try:
        number = Decimal(value)
    except InvalidOperation as error:
        raise argparse.ArgumentTypeError("expected a microsecond budget") from error
    if not number.is_finite() or number < 0:
        raise argparse.ArgumentTypeError("expected a finite, nonnegative budget")
    return number


def parse_thread(value: str) -> tuple[int, int]:
    match = re.fullmatch(r"([0-9]+):([0-9]+)", value)
    if match is None:
        raise argparse.ArgumentTypeError("expected PID:TID, for example 220:3")
    return int(match[1]), int(match[2])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trace", type=Path, help="text export from QNX traceprinter")
    parser.add_argument("--thread", type=parse_thread, metavar="PID:TID", help="measure one thread")
    parser.add_argument("--probe-window", choices=("idle", "busy"), help="use the marked probe thread and capture window")
    parser.add_argument("--clock-hz", type=positive_int, help="supply the clock frequency if absent")
    parser.add_argument("--budget-us", type=parse_budget, help="fail if a measured wait exceeds this many microseconds")
    parser.add_argument("--baseline", type=Path, help="compare to another traceprinter export")
    parser.add_argument("--baseline-thread", type=parse_thread, metavar="PID:TID", help="map the baseline to a different thread ID")
    parser.add_argument("--baseline-probe-window", choices=("idle", "busy"), help="use the marked baseline probe")
    parser.add_argument("--baseline-clock-hz", type=positive_int, help="supply the baseline frequency if absent")
    parser.add_argument("--max-p95-regression-us", type=parse_budget, help="fail if p95 grew by more than this number of microseconds")
    parser.add_argument("--compare-threads", action="store_true", help="inspect equal PID:TID pairs in two unfiltered captures")
    parser.add_argument("--min-samples", type=positive_int, help="require this many complete waits per analysed capture")
    parser.add_argument("--synchronized-cpus", action="store_true", help="allow pairs crossing CPU clocks you verified are synchronized")
    parser.add_argument("--top", type=positive_int, default=200, help="number of longest waits to include (default 200)")
    parser.add_argument("--output", type=Path, help="save JSON here instead of writing it to stdout")
    parser.add_argument("--html", type=Path, help="export a self-contained interactive report")
    args = parser.parse_args()
    baseline_options = (args.baseline_thread, args.baseline_probe_window, args.baseline_clock_hz, args.max_p95_regression_us)
    if args.baseline is None and (args.compare_threads or any(option is not None for option in baseline_options)):
        parser.error("baseline comparison options require --baseline")
    if args.compare_threads and any((args.thread, args.probe_window, args.baseline_thread, args.baseline_probe_window)):
        parser.error("--compare-threads needs two unfiltered captures. Use --thread to verify a single match.")
    if args.baseline_thread is not None and args.thread is None and args.probe_window is None:
        parser.error("--baseline-thread requires a candidate thread or probe window")
    try:
        sources = {args.trace.resolve()}
        if args.baseline is not None:
            sources.add(args.baseline.resolve())
        outputs = [path.resolve() for path in (args.output, args.html) if path is not None]
        if len(set(outputs)) != len(outputs) or sources.intersection(outputs):
            raise ValueError("Use distinct paths for the source trace and each report.")
        before, after = ({}, {}) if args.compare_threads else (None, None)
        minimum = args.min_samples or 1
        report = analyse(
            load_trace(args.trace, selected_thread=args.thread),
            selected_thread=args.thread, probe_window=args.probe_window,
            synchronized_cpus=args.synchronized_cpus,
            clock_hz=args.clock_hz, budget_us=args.budget_us, top=args.top,
            thread_stats=after, minimum=minimum,
        )
        insufficient = report["count"] < minimum
        comparison = None
        if args.baseline is not None:
            baseline_thread = args.baseline_thread if args.baseline_probe_window else args.baseline_thread or args.thread
            baseline = analyse(
                load_trace(args.baseline, selected_thread=baseline_thread),
                selected_thread=baseline_thread, probe_window=args.baseline_probe_window,
                synchronized_cpus=args.synchronized_cpus, clock_hz=args.baseline_clock_hz, top=0,
                thread_stats=before, minimum=minimum,
            )
            insufficient |= baseline["count"] < minimum
            comparison = compare(baseline, report, args.max_p95_regression_us, minimum)
            report["comparison"] = comparison
            if args.compare_threads:
                comparison["threads"] = compare_threads(before, after, baseline, report, minimum)
        if args.min_samples is not None:
            report["sample_requirement"] = {"minimum": minimum, "met": not insufficient}
        payload = json.dumps(report, indent=2, allow_nan=False) + "\n"
        if args.html is not None:
            template = Path(__file__).with_name("report-template.html").read_text(encoding="utf-8")
            safe_payload = json.dumps(report, separators=(",", ":"), allow_nan=False).replace("<", "\\u003c")
            write_report(args.html, template.replace("__DISPATCH_LEDGER_DATA__", safe_payload))
        if args.output is not None:
            write_report(args.output, payload)
        elif args.html is None:
            sys.stdout.write(payload)
    except (OSError, UnicodeError, ValueError) as error:
        parser.exit(2, f"dispatch-ledger: {error}\n")
    result = {"exceeded": 1, "indeterminate": 2}.get(report["budget_status"], 0)
    if args.min_samples is not None and insufficient:
        return 2
    if args.max_p95_regression_us is not None:
        return max(result, {"regression": 1, "indeterminate": 2}.get(comparison["status"], 0))
    return result


if __name__ == "__main__":
    raise SystemExit(main())
