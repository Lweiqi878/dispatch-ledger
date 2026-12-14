# Capture a dispatch comparison on QNX 8.0

The probe runs timed sleeps 5 ms apart against the monotonic clock. In the busy case one sibling thread competes for the same CPU. The program reports the observed process and thread IDs and requests two QNX user events to mark the workload. Dispatch Ledger reads the capture’s kernel thread transitions to measure ready-to-running waits. [QNX timer reference](https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.lib_ref/topic/c/clock_nanosleep.html) · [QNX user event reference](https://www.qnx.com/developers/docs/8.0/com.qnx.doc.sat/topic/events_User_class.html)

## Build and capture

Compile on the SDP 8.0 host. This example selects an x86_64 QNX target. Transfer the resulting executable to the QNX target through your normal project workflow. [QNX qcc reference](https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.utilities/topic/q/qcc.html)

```sh
qcc -Vgcc_ntox86_64 -std=c11 -O2 -Wall -Wextra -o dispatch-probe examples/qnx/dispatch_probe.c
```

Run the following from a fresh capture directory on your QNX test target with tracing privileges and `dispatch-probe` available there. The mask `0x1` selects CPU 0 and is inherited by the competing thread. Change the mask consistently for both captures if your target reserves that CPU. [QNX tracelogger reference](https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.utilities/topic/t/tracelogger.html) · [QNX CPU-affinity command](https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.utilities/topic/o/on.html)

```sh
set -e
for scenario in idle busy; do
    tracelogger -s 4 -f "$scenario.kev" &
    trace_pid=$!
    sleep 1
    on -R 0x1 ./dispatch-probe "$scenario" 100 > "$scenario-probe.json"
    wait "$trace_pid"
done
```

The probe JSON gives the PID and TID for each run. Verify that the trace configuration includes thread states and user events. Each export should contain a begin and end marker carrying the `dispatch-ledger` label. Timing values depend on what the scheduler did during that capture.

## Compare on the host

Copy the captures to the host and convert both `.kev` files to the full-width text format. Dispatch Ledger finds the target threads from the marks and measures intervals with both ends inside each marked window. The report retains the original marker and event line numbers. [QNX traceprinter reference](https://www.qnx.com/developers/docs/8.0/com.qnx.doc.neutrino.utilities/topic/t/traceprinter.html)

```sh
traceprinter -n -f idle.kev -p 't:0x%016c CPU:%02C %-16Z:%-18z' -o idle.trace.txt
traceprinter -n -f busy.kev -p 't:0x%016c CPU:%02C %-16Z:%-18z' -o busy.trace.txt
python dispatch_ledger.py busy.trace.txt --probe-window busy --baseline idle.trace.txt --baseline-probe-window idle --html target-comparison.html
```

Read the event coverage alongside p95. A scheduling increase is possible when the threads contend, and a measured increase describes the captured workload and target. Apply a threshold only after establishing the range of your own repeat runs.

The portable idle and busy paths were compiled and exercised on Linux. Execution of the QNX tracing calls and the capture walkthrough requires the QNX target.
