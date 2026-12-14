# Which QNX thread missed its dispatch target?

An application team allows the 95th percentile of dispatch latency to increase by 10 µs between releases. Its system-wide check passes. A periodic worker still misses its deadline. In this ten-minute lab you will find the affected thread, verify one interval by hand and turn the diagnosis into a repeatable host-side check.

Download and extract the [source ZIP](https://github.com/Lweiqi878/dispatch-ledger/archive/refs/tags/v1.0.0.zip). Run from the repository root with Python 3.10 or newer and a browser. The first four steps run offline on Windows, Linux or macOS. The two bundled traces simulate QNX `traceprinter` text output. All times in the exercise are synthetic. The final step uses your own QNX SDP 8.0 environment.

## 1. Reproduce the passing check

```sh
python dispatch_ledger.py demo/synthetic-two-core.trace.txt --baseline demo/synthetic-baseline.trace.txt --compare-threads --min-samples 20 --max-p95-regression-us 10 --html paired.html --output paired.json
```

Open `paired.html` in your browser. There are 96 complete waits on either side. The aggregate p95 goes from 66 to 70 µs. The increase is 4 µs, below the specified limit. The command exits with code `0`.

Before opening **Thread comparisons**, predict which of the three included threads accounts for the longest waits. A long maximum alone cannot tell you how much a thread changed between builds.

## 2. Follow the two ranks back to the events

![The two source pairs selected in the thread comparison](thread-comparison.png)

Select **408:2**. Each trace contains 32 complete waits for that thread. With nearest-rank percentiles, the 31st smallest wait is the p95. That explains why the candidate p95 is 187 µs even though its largest observed delay is 244 µs.

| Export | THREADY line | THRUNNING line | Elapsed cycles | p95 |
| --- | ---: | ---: | ---: | ---: |
| [Baseline](../demo/synthetic-baseline.trace.txt#L36-L37) | 36 | 37 | 2,600 | 26 µs |
| [Candidate](../demo/synthetic-two-core.trace.txt#L120-L123) | 120 | 123 | 18,700 | 187 µs |

Look at candidate lines 121–122. They belong to another thread on CPU 1. Matching the next line in the file would give the wrong result. Subtract the counters on lines 120 and 123 and apply the candidate export's own `TRACE_CYCLES_PER_SEC`.

```sh
python -c "print((0x100028dfac - 0x10002896a0) * 1000000 / 100000000)"
```

Expect `187.0`. The baseline uses 2,600 cycles at the same frequency, so the worker's p95 increased by **161 µs**. The other two comparable threads are unchanged. The three spikes land in the top 5% of the pooled set, above its p95.

Now select **820:1**. The report withholds the delta for this thread because its events cross CPU clocks. Check your target's clock synchronization before considering `--synchronized-cpus`.

## 3. Guard the actual worker

The example generator keeps the worker's ID fixed. In real captures, verify the PID and TID against the program log or your own markers. Operating systems can reuse IDs. Pass `--baseline-thread PID:TID` if the worker had a different ID in the earlier run.

```sh
python dispatch_ledger.py demo/synthetic-two-core.trace.txt --baseline demo/synthetic-baseline.trace.txt --thread 408:2 --min-samples 20 --max-p95-regression-us 10 --html worker.html --output worker.json
```

Expect exit `1`. The worker changed by more than 10 µs. The `comparison` section in `worker.json` gives both sample counts and the exact scope. The first command used the pooled population for its limit. Selecting a thread inside an HTML report only changes the displayed rows. It cannot change what the CLI measured.

## 4. Test how the check behaves with too little data

Change `--min-samples 20` to `--min-samples 33` in the worker command. The same 32 waits fall short. Expect exit `2` and an indeterminate comparison. A CI job can request another capture instead of accepting a short run. Choose a sample requirement and limit from repeated steady workloads on your own platform.

Run `python -m unittest -v` to check the arithmetic against the source lines. The tests also repeat the comparison with different clock frequencies, missing threads, unparseable events and a single displayed row.

## 5. Move from this exercise to QNX 8.0

1. Follow [the capture guide](../examples/qnx/README.md) to build the C probe using the QNX SDP 8.0 x86_64 toolchain and run it on a tracing-enabled target. The probe emits begin and end markers around timed waits. Check both marker flags in the probe's JSON.
2. Export each kernel event file on the host using [traceprinter](https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.utilities/topic/t/traceprinter.html). The `-n` option keeps arguments on one line. The `%016c` conversion preserves the full counter width.
3. Compare only complete dispatch intervals between the probe markers. For this first run, inspect the observed counts before choosing a time budget.

```sh
python dispatch_ledger.py busy.trace.txt --probe-window busy --baseline idle.trace.txt --baseline-probe-window idle --html target.html --output target.json
```

If there is no pair, check the saved user markers, the thread event class and the capture window. If latency increased under contention, repeat the experiment at a fixed priority and placement. A longer ready interval shows that the scheduler dispatched the thread later. Establishing why requires the surrounding workload and scheduling events.

**Verification boundary.** The checked-in examples exercise the host analyser and the inspection workflow. A fresh QNX 8.0 target capture remains unverified. The public [all-classes example in the 8.0 manual](https://www.qnx.com/developers/docs/8.0/com.qnx.doc.sat/topic/tutorial-intro_ALL_CLASSES.C.html) carries an older 6.4.1 trace header.
