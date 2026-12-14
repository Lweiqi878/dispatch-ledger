# Dispatch Ledger

Dispatch Ledger measures how long QNX threads wait between a recorded ready state and their next running state. It converts each observed interval into a trace line pair, so a timing regression identified in CI can be investigated in the original capture. Compare two releases using their independently calibrated timer frequencies and open an interactive report as a single HTML file.

## Find the worker hidden by a passing system check

In a reproducible two-core example, the overall p95 grows by just 4 µs. One worker gets 161 µs slower at p95. The report shows the exact pair of events responsible for the selected percentile in each file.

[Follow the ten-minute lab](lab/README.md) · [Download the interactive comparison](https://github.com/Lweiqi878/dispatch-ledger/releases/download/v1.0.0/compare-threads.html)

![Source lines for a single worker in two traces](lab/thread-comparison.png)

Run the following in the repository root, then open `paired.html` in a browser. The analysis runs locally with Python 3.10 or newer.

```sh
python dispatch_ledger.py demo/synthetic-two-core.trace.txt --baseline demo/synthetic-baseline.trace.txt --compare-threads --min-samples 20 --max-p95-regression-us 10 --html paired.html --output paired.json
```

`--compare-threads` adds a descriptive comparison for every numeric PID:TID in two unfiltered captures. It keeps both representative line pairs even with `--top 1`. Check that the IDs describe the same workload before interpreting the change. Use `--thread` and optionally `--baseline-thread` to apply a limit to a specific worker.

`--min-samples` requires the requested number of complete waits in each analysed scope. A short capture returns exit code `2`. The optional thread table also withholds deltas for individual matches below the same floor. The table never changes the scope of a gate.

## Open the demonstration

Three recorded waits exceed 80 µs and the longest takes 244 µs. Select a bar or a table row to inspect the originating CPU, cycle count and line number of each event. The demonstration uses a deterministic simulation. [Download the synthetic two-core report](https://github.com/Lweiqi878/dispatch-ledger/releases/download/v1.0.0/dispatch-ledger-demo.html) · [Watch the 42-second walkthrough](demo/dispatch-ledger-walkthrough.mp4)

## Analyse a QNX capture

Export an existing kernel-event capture on a host with QNX SDP 8.0. The full-width cycle format preserves integer precision, and the frequency in the exported header calibrates those cycles to microseconds. [QNX traceprinter reference](https://qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.utilities/topic/t/traceprinter.html)

```sh
traceprinter -n -f capture.kev -p 't:0x%016c CPU:%02C %-16Z:%-18z' -o capture.trace.txt
python dispatch_ledger.py capture.trace.txt --thread 408:2 --budget-us 80 --output result.json --html result.html
```

Python 3.10 or later runs the analyser with its standard library. The HTML report works offline in a browser. A headerless export remains usable in cycles. Supply a measured frequency with `--clock-hz` to enable microsecond thresholds. [QNX capture format example](https://qnx.com/developers/docs/8.0/com.qnx.doc.sat/topic/datainterpretation_Using_traceprinter.html)

Compare the same workload across versions. Use `--baseline-thread` if the equivalent thread has a different PID or TID in the reference run. A separately calibrated reference can use `--baseline-clock-hz`.

```sh
python dispatch_ledger.py candidate.trace.txt --thread 408:2 --baseline baseline.trace.txt --baseline-thread 407:2 --max-p95-regression-us 10 --html regression.html
```

For large host captures, specify the thread when its PID and TID are known. The analyser reads the whole export for clock and parse diagnostics and retains only the selected thread's events. On a synthetic 84 MB Windows fixture containing 1.2 million thread rows, the same report took about 2 seconds and 23 MiB peak working set, down from about 4.7 seconds and 274 MiB before this change. The two modes produced identical JSON, including the original source line references.

Exit code `0` indicates completion with no failed or indeterminate configured threshold. `1` identifies an observed budget breach or p95 regression. `2` identifies unusable input or a threshold whose result is indeterminate. Strict thresholds compare the unrounded observed values. Percentiles use nearest rank.

[Capture a reproducible idle and contended workload on QNX 8.0](examples/qnx/README.md) to exercise this case with your own scheduler and tracing configuration.

## Reading the evidence

- Source line numbers refer to the text export and the original hexadecimal cycle counters appear beside them.
- The report records superseded or interrupted ready states, missing partners, and thread rows the parser could not read. A gate with unreadable rows or zero complete samples is indeterminate.
- By default, threads recorded on more than one CPU are excluded. Use `--synchronized-cpus` after verifying the target's clocks. [QNX clock guidance](https://qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.utilities/topic/t/tracelogger.html)
- Read the summary within the recorded capture window and selected thread scope. A measured wait describes scheduling latency. Identifying the cause requires other events from the trace.

## Reproduce the demonstration

```sh
python -m unittest -v
python demo/make_fixture.py
python dispatch_ledger.py demo/synthetic-two-core.trace.txt --baseline demo/synthetic-baseline.trace.txt --budget-us 80 --max-p95-regression-us 1 --output demo/synthetic-report.json --html demo/dispatch-ledger-demo.html
```

The last command returns `1` by design. It reports 96 measured waits, three budget breaches and a p95 increase from 66 to 70 µs. Selecting the affected thread `408:2` raises the observed p95 from 26 to 187 µs.

Current verification covers Windows host execution, synthetic captures and three trace excerpts from the QNX 8.0 manual. Run `python lab/check_manual.py` to repeat the optional online format check. It reads three public documentation pages, checks the excerpt hashes and reports the trace header versions. The manual contains historical examples. Validation against a fresh QNX SDP 8.0 target capture is pending.

OpenAI Codex assisted with implementation, tests and documentation. The walkthrough shows the Windows host report on synthetic inputs.
