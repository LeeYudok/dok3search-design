#!/usr/bin/env python3
"""Merge two or more conformance reports (from run.py) into a Markdown comparison.

    python3 conformance/compare.py reports/rust.json reports/go.json > report.md

Exit code 1 when any implementation failed a case or the implementations
disagree on a case's pass/fail result, so CI can gate on parity.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        print(__doc__, file=sys.stderr)
        return 2
    reports = [json.loads(Path(p).read_text(encoding="utf-8")) for p in argv]
    names = [f"{r['impl']}" + (f" ({r['impl_version']})" if r.get("impl_version") else "") for r in reports]
    out: list[str] = []
    first = reports[0]
    out.append("# dok3search conformance comparison\n")
    out.append(f"- Suite: `{first['suite']}` version `{first['suite_version']}`")
    out.append(f"- Corpus version: `{first['corpus_version']}`")
    for name, r in zip(names, reports):
        out.append(f"- {name}: {r.get('platform', '')}, repeat={r.get('repeat')}")
    out.append("")

    out.append("## Summary\n")
    out.append("| Metric | " + " | ".join(names) + " |")
    out.append("| --- |" + " ---: |" * len(names))
    rows = [
        ("Cases passed", lambda s: f"{s.get('passed')}/{s.get('cases')}"),
        ("Mean P@10", lambda s: s.get("mean_p_at_10")),
        ("Mean Recall@10", lambda s: s.get("mean_recall_at_10")),
        ("Latency p50 (ms)", lambda s: s.get("latency_p50_ms")),
        ("Latency p95 (ms)", lambda s: s.get("latency_p95_ms")),
        ("Timed requests", lambda s: s.get("timed_requests")),
        ("Total requests", lambda s: s.get("total_requests")),
    ]
    for label, fn in rows:
        out.append(f"| {label} | " + " | ".join(str(fn(r.get("summary", {}))) for r in reports) + " |")
    out.append("")

    out.append("## Per case\n")
    out.append("Cell: pass · misses/false positives · P@10/Recall@10 (search cases) · p95 ms\n")
    out.append("| Case | " + " | ".join(names) + " |")
    out.append("| --- |" + " --- |" * len(names))
    by_id = [{c["id"]: c for c in r.get("results", [])} for r in reports]
    case_ids = [c["id"] for c in first.get("results", [])]
    disagreements = []
    failed = False
    for cid in case_ids:
        cells = []
        passes = []
        for results in by_id:
            c = results.get(cid)
            if c is None:
                cells.append("missing")
                passes.append(None)
                failed = True
                continue
            passes.append(c["pass"])
            failed |= not c["pass"]
            m = c.get("metrics", {})
            pr = f" · {m['p_at_10']}/{m['recall_at_10']}" if "p_at_10" in m else ""
            cells.append(
                f"{'✅' if c['pass'] else '❌'} · {len(c['misses'])}/{len(c['false_positives'])}{pr} · {c['latency_ms']['p95']}"
            )
        if len(set(passes)) > 1:
            disagreements.append(cid)
        out.append(f"| `{cid}` | " + " | ".join(cells) + " |")
    out.append("")

    out.append("## Failures\n")
    any_fail = False
    for name, r in zip(names, reports):
        if r.get("error"):
            out.append(f"- **{name}** error: {r['error']}")
            any_fail = True
            failed = True
        for c in r.get("results", []):
            if not c["pass"]:
                any_fail = True
                out.append(f"- **{name}** `{c['id']}`: {'; '.join(c['failures'])}")
    if not any_fail:
        out.append("None.")
    if disagreements:
        out.append("\nImplementations disagree on: " + ", ".join(f"`{d}`" for d in disagreements))
    print("\n".join(out))
    return 1 if failed or disagreements else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
