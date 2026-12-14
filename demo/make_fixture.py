"""Generate a synthetic two-core trace with reproducible dispatch stalls."""

from pathlib import Path


def demo_trace(regressed: bool) -> str:
    rows = []
    for cycle in range(32):
        start = 68_719_476_736 + cycle * 140_000
        wait = 12 + cycle * 7 % 21
        if regressed:
            wait = {8: 128, 19: 187, 31: 244}.get(cycle, wait)
        for offset, pid, tid, cpu, wait_us in (
            (0, 408, 2, 0, wait),
            (29000, 408, 5, 0, 31 + cycle * 11 % 42),
            (9000, 615, 1, 1, 17 + cycle * 7 % 23),
        ):
            ready = start + offset
            rows.append((ready, cpu, "THREADY", pid, tid))
            rows.append((ready + wait_us * 100, cpu, "THRUNNING", pid, tid))
    rows.extend(((68_719_477_800, 1, "THREADY", 820, 1), (68_719_481_900, 0, "THRUNNING", 820, 1)))
    lines = [
        "SYNTHETIC Dispatch Ledger fixture. No QNX system was captured.",
        "TRACE_CYCLES_PER_SEC:: 100000000",
        " -- KERNEL EVENTS --",
    ]
    for cycle, cpu, state, pid, tid in sorted(rows):
        lines.append(f"t:0x{cycle:016x} CPU:{cpu:02} THREAD  :{state:<18} pid:{pid} tid:{tid}")
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    for name, regressed in (("synthetic-baseline", False), ("synthetic-two-core", True)):
        path = Path(__file__).with_name(name + ".trace.txt")
        path.write_text(demo_trace(regressed), encoding="utf-8", newline="\n")
