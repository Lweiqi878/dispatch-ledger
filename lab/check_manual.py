"""Opt-in check of a public QNX manual excerpt. No manual text is stored or executed."""

from hashlib import sha256
import html
import json
from pathlib import Path
import re
import sys
from urllib.request import urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from dispatch_ledger import analyse, read_trace


ROOT = "https://www.qnx.com/developers/docs/8.0/com.qnx.doc.sat/topic/tutorial-intro_"
CASES = [
    ("ALL_CLASSES", "b833ae786db91091eede1053bb12f5f7c32963175804c2c988c3218e729f20b2", 15, 1),
    ("ONE_CLASS", "f71fd2576194d91002f0264dc485a36a8817a43a6cb53175d4725d99c0623a35", 32, 0),
    ("USR_EVENT_SIMPLE", "f677c34a1635d31bdd47195a9fdce10b90a81dd13b5a2f573e5c8d3faeca1632", 2, 0),
]


def verify(name, digest, events, count):
    url = ROOT + name + ".C.html"
    with urlopen(url, timeout=25) as response:
        page = response.read(2_000_000).decode("utf-8")
    exports = [html.unescape(re.sub(r"<[^>]*>", "", text)).strip()
               for text in re.findall(r"<pre\b[^>]*>(.*?)</pre>", page, re.S)
               if "TRACE_CYCLES_PER_SEC" in text]
    if len(exports) != 1 or sha256(exports[0].encode()).hexdigest() != digest:
        raise ValueError(f"Reference content changed at {url}. Review the example before using it.")
    report = analyse(read_trace(exports[0].splitlines()))
    if (report["coverage"]["thread_events"] != events or report["coverage"]["malformed_thread_rows"]
            or report["clock_hz"] != 736629000 or report["count"] != count):
        raise ValueError(f"Unexpected trace interpretation for {name}.")
    if count and report["waits"][0]["cycles"] != "503":
        raise ValueError("Expected a 503-cycle dispatch interval.")
    release = re.search(r"TRACE_SYS_RELEASE::\s*([.0-9]+)", exports[0])
    return {"example": name, "url": url, "excerpt_sha256": digest,
            "capture_release": release[1] if release else None, "thread_events": events,
            "complete_pairs": count, "p95_cycles": report["p95_cycles"]}


if __name__ == "__main__":
    try:
        print(json.dumps([verify(*case) for case in CASES], indent=2))
    except (OSError, ValueError) as error:
        raise SystemExit(f"Manual check incomplete. {error}") from error
