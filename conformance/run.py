#!/usr/bin/env python3
"""dok3search REST conformance runner (Python standard library only).

Starts one dok3search server (dok3search-rs or dok3search-go) on the fixed
synthetic corpus, runs `cases.json` over HTTP, and writes a JSON report with
per-case pass/fail, misses/false positives, P@10, Recall@10, p50/p95 latency
and request counts. Exit code 1 when any case fails.

    python3 conformance/run.py --impl rust --server ./target/release/dok3search
    python3 conformance/run.py --impl go   --server ./bin/dok3search
    python3 conformance/compare.py reports/rust.json reports/go.json

P@10 is |relevant ∩ returned[:10]| / |returned[:10]| (1.0 when both are
empty, 0.0 when nothing relevant exists but something was returned).
Recall@10 is |relevant ∩ returned[:10]| / |relevant| (1.0 when no relevant).
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import socket
import statistics
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent


class Client:
    def __init__(self, base: str, tokens: dict[str, str]):
        self.base = base.rstrip("/")
        self.tokens = tokens
        self.requests = 0

    def call(self, method, path, body=None, principal="public", admin_headers=False):
        data = None if body is None else json.dumps(body).encode()
        headers = {"Accept": "application/json"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        token = self.tokens.get(principal)
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if admin_headers:
            headers["Origin"] = self.base
            headers["Sec-Fetch-Site"] = "same-origin"
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=headers)
        self.requests += 1
        start = time.perf_counter()
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                raw = resp.read()
                status = resp.status
        except urllib.error.HTTPError as err:
            raw = err.read()
            status = err.code
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        try:
            payload = json.loads(raw.decode() or "null")
        except ValueError:
            payload = {"_raw": raw[:500].decode(errors="replace")}
        return status, payload, elapsed_ms


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def percentile(values, pct):
    if not values:
        return 0.0
    ordered = sorted(values)
    k = max(0, min(len(ordered) - 1, round(pct / 100.0 * (len(ordered) - 1))))
    return ordered[k]


def wait_ready(client: Client, proc, timeout: float):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if proc is not None and proc.poll() is not None:
            raise RuntimeError(f"server exited early with code {proc.returncode}")
        try:
            status, payload, _ = client.call("GET", "/health/ready")
            if status == 200 and isinstance(payload, dict) and payload.get("status") == "ready":
                return payload
        except OSError:
            pass
        time.sleep(0.3)
    raise RuntimeError("server did not become ready in time")


def run_setup(client: Client, suite: dict, corpus_root: Path):
    log = []
    for step in suite["setup"]:
        if "wait_until_files" in step or "wait_until_search" in step:
            deadline = time.time() + step.get("timeout_secs", 60)
            ok = False
            while time.time() < deadline:
                if "wait_until_files" in step:
                    want = dict(step["wait_until_files"])
                    need = want.pop("min_files")
                    _, payload, _ = client.call("POST", "/api/v1/files", want, step["principal"])
                    ok = isinstance(payload, dict) and len(payload.get("files", [])) >= need
                else:
                    want = dict(step["wait_until_search"])
                    need = want.pop("min_hits")
                    _, payload, _ = client.call("POST", "/api/v1/search", want, step["principal"])
                    ok = isinstance(payload, dict) and len(payload.get("hits", [])) >= need
                if ok:
                    break
                time.sleep(0.5)
            log.append({"id": step["id"], "ok": ok})
            if not ok:
                raise RuntimeError(f"setup step {step['id']} timed out")
            continue
        body = json.loads(
            json.dumps(step.get("body")).replace("{corpus_extra}", str(corpus_root / "extra"))
        )
        status, payload, _ = client.call(
            step["method"], step["path"], body, step["principal"], step.get("admin_headers", False)
        )
        ok = status in step.get("expect_status", [200])
        log.append({"id": step["id"], "ok": ok, "status": status})
        if not ok:
            raise RuntimeError(f"setup step {step['id']} returned {status}: {payload}")
    return log


def check_search(case, payload):
    failures = []
    hits = payload.get("hits", []) if isinstance(payload, dict) else []
    returned = [h.get("document_id") for h in hits][:10]
    relevant = case.get("relevant", [])
    rel, got = set(relevant), set(returned)
    misses = sorted(rel - got)
    false_pos = sorted(got - rel) if case["expect"] == "exact" else []
    expect = case["expect"]
    if expect in ("exact", "include") and misses:
        failures.append(f"missing {misses}")
    if expect == "exact" and false_pos:
        failures.append(f"unexpected {false_pos}")
    if expect == "exclude_scopes":
        leaked = [
            h.get("document_id")
            for h in hits
            if h.get("acl_scope") in case["forbidden_scopes"] or h.get("document_id") in case.get("forbidden_ids", [])
        ]
        if leaked:
            failures.append(f"ACL leak {leaked}")
    if expect == "require_scopes":
        scopes = {h.get("acl_scope") for h in hits}
        for scope in case["required_scopes"]:
            if scope not in scopes:
                failures.append(f"no hit with scope {scope}")
    if case.get("first") and (not returned or returned[0] != case["first"]):
        failures.append(f"first hit {returned[:1]} != {case['first']}")
    inter = len(rel & got)
    if returned:
        p10 = inter / len(returned)
    else:
        p10 = 1.0 if not rel else 0.0
    r10 = inter / len(rel) if rel else 1.0
    metrics = {"p_at_10": round(p10, 4), "recall_at_10": round(r10, 4), "returned": returned}
    return failures, metrics, misses, false_pos


def check_files(case, payload):
    failures = []
    if not isinstance(payload, dict):
        return [f"bad payload {payload!r}"], {}, [], []
    files = payload.get("files")
    unmatched = payload.get("unmatched")
    if not isinstance(files, list) or not isinstance(unmatched, list):
        return [f"files/unmatched must be arrays, got {payload!r}"[:300]], {}, [], []
    expected = case["expect_files"]
    got_paths = [(f.get("source_id"), f.get("path")) for f in files]
    if len(files) != len(expected):
        failures.append(f"expected {len(expected)} files, got {got_paths}")
    for i, want in enumerate(expected):
        if i >= len(files):
            break
        item = files[i]
        for key, value in want.items():
            if key == "body_contains":
                if value not in (item.get("body") or ""):
                    failures.append(f"files[{i}].body lacks {value!r}")
            elif key == "body_absent":
                if "body" in item:
                    failures.append(f"files[{i}].body should be omitted")
            elif item.get(key) != value:
                failures.append(f"files[{i}].{key}={item.get(key)!r} != {value!r}")
        for required in ("document_id", "source", "source_id", "path", "name", "title", "language", "acl_scope"):
            if required not in item:
                failures.append(f"files[{i}] missing field {required}")
    if unmatched != case["expect_unmatched"]:
        failures.append(f"unmatched {unmatched} != {case['expect_unmatched']}")
    def key(item):
        return f"{item.get('source_id')}:{item.get('path')}" if "source_id" in item else str(item.get("path"))

    want_keys = {key(w) for w in expected}
    got_keys = {key(f) if any("source_id" in w for w in expected) else str(f.get("path")) for f in files}
    misses = sorted(want_keys - got_keys)
    false_pos = sorted(got_keys - want_keys)
    return failures, {"files": got_paths, "unmatched": unmatched}, misses, false_pos


def check_flow(client, case, latencies):
    """search(ident) -> POST /api/v1/files(paths) -> re-check whole identifier in body."""
    failures = []
    status, payload, ms = client.call(
        "POST", "/api/v1/search", {"query": case["identifier"], "search_mode": "ident", "limit": 50}, case["principal"]
    )
    latencies.append(ms)
    hits = payload.get("hits", []) if status == 200 else []
    by_source: dict[str, list[str]] = {}
    for h in hits:
        path = h.get("sample_path") or h.get("path") or ""
        if path:
            by_source.setdefault(h.get("source_id") or "", []).append(path)
    confirmed = []
    for source_id, paths in sorted(by_source.items()):
        status, files, ms = client.call(
            "POST", "/api/v1/files", {"source_id": source_id, "paths": paths, "include_body": True}, case["principal"]
        )
        latencies.append(ms)
        if status != 200:
            failures.append(f"files lookup status {status}")
            continue
        for f in files.get("files", []):
            body = f.get("body") or ""
            if is_whole_identifier_in(body, case["identifier"]):
                confirmed.append(f["path"])
        if files.get("unmatched"):
            failures.append(f"search hits not resolvable by path: {files['unmatched']}")
    want = sorted(case["expect_reference_paths"])
    if sorted(confirmed) != want:
        failures.append(f"confirmed references {sorted(confirmed)} != {want}")
    return failures, {"confirmed": sorted(confirmed)}, sorted(set(want) - set(confirmed)), sorted(set(confirmed) - set(want))


def is_whole_identifier_in(text: str, ident: str) -> bool:
    start = 0
    while True:
        i = text.find(ident, start)
        if i < 0:
            return False
        before = text[i - 1] if i > 0 else " "
        after = text[i + len(ident)] if i + len(ident) < len(text) else " "
        if not (before.isalnum() or before == "_") and not (after.isalnum() or after == "_"):
            return True
        start = i + 1


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--impl", required=True, help="implementation label, e.g. rust or go")
    ap.add_argument("--server", help="server binary to start (omit with --base-url)")
    ap.add_argument("--base-url", help="use an already running server prepared with this suite's env")
    ap.add_argument("--impl-version", default="", help="implementation version or git sha for the report")
    ap.add_argument("--cases", default=str(HERE / "cases.json"))
    ap.add_argument("--corpus", default=str(HERE / "corpus"))
    ap.add_argument("--repeat", type=int, default=20, help="timed repetitions per case for p50/p95")
    ap.add_argument("--report", help="write JSON report here")
    ap.add_argument("--keep-data", action="store_true")
    args = ap.parse_args()

    suite = json.loads(Path(args.cases).read_text(encoding="utf-8"))
    corpus_root = Path(args.corpus).resolve()
    proc = None
    data_dir = None
    log_path = None
    if args.base_url:
        base = args.base_url
    else:
        if not args.server:
            ap.error("--server or --base-url is required")
        port = free_port()
        base = f"http://127.0.0.1:{port}"
        data_dir = Path(tempfile.mkdtemp(prefix=f"dok3-conf-{args.impl}-"))
        env = {k: v for k, v in os.environ.items() if not k.startswith("DOK3_")}
        env.update(
            DOK3_BIND="127.0.0.1",
            DOK3_PORT=str(port),
            DOK3_SOURCE_DIR=str(corpus_root / "main"),
            DOK3_DATA_DIR=str(data_dir / "data"),
            DOK3_ENABLE_ADMIN="true",
            DOK3_AUTH_MODE="bearer",
            DOK3_AUTH_TOKENS=suite["auth_tokens_env"],
            DOK3_FAST_STARTUP="false",
        )
        log_path = data_dir / "server.log"
        proc = subprocess.Popen(
            [str(Path(args.server).resolve())],
            env=env,
            cwd=str(data_dir),
            stdout=open(log_path, "wb"),
            stderr=subprocess.STDOUT,
        )

    client = Client(base, suite["principals"])
    report = {
        "suite": suite["suite"],
        "suite_version": suite["version"],
        "corpus_version": suite["corpus_version"],
        "impl": args.impl,
        "impl_version": args.impl_version,
        "platform": f"{platform.system()} {platform.machine()} / Python {platform.python_version()}",
        "repeat": args.repeat,
    }
    exit_code = 0
    try:
        ready = wait_ready(client, proc, 300)
        report["ready"] = {k: ready.get(k) for k in ("mode", "document_count")}
        report["setup"] = run_setup(client, suite, corpus_root)
        results = []
        all_latency = []
        for case in suite["cases"]:
            latencies: list[float] = []
            if case["kind"] == "flow":
                failures, metrics, misses, false_pos = check_flow(client, case, latencies)
            else:
                path = "/api/v1/search" if case["kind"] == "search" else "/api/v1/files"
                status, payload, ms = client.call("POST", path, case["request"], case["principal"])
                if status != 200:
                    failures, metrics, misses, false_pos = [f"HTTP {status}: {payload}"[:300]], {}, [], []
                elif case["kind"] == "search":
                    failures, metrics, misses, false_pos = check_search(case, payload)
                else:
                    failures, metrics, misses, false_pos = check_files(case, payload)
                for _ in range(max(0, args.repeat)):
                    _, _, ms = client.call("POST", path, case["request"], case["principal"])
                    latencies.append(ms)
            all_latency.extend(latencies)
            results.append(
                {
                    "id": case["id"],
                    "kind": case["kind"],
                    "pass": not failures,
                    "failures": failures,
                    "misses": misses,
                    "false_positives": false_pos,
                    "metrics": metrics,
                    "latency_ms": {
                        "p50": round(percentile(latencies, 50), 3),
                        "p95": round(percentile(latencies, 95), 3),
                        "requests": len(latencies),
                    },
                }
            )
        search_cases = [r for r in results if r["kind"] == "search" and "p_at_10" in r["metrics"]]
        report["results"] = results
        report["summary"] = {
            "cases": len(results),
            "passed": sum(r["pass"] for r in results),
            "failed": [r["id"] for r in results if not r["pass"]],
            "mean_p_at_10": round(statistics.mean(r["metrics"]["p_at_10"] for r in search_cases), 4) if search_cases else None,
            "mean_recall_at_10": round(statistics.mean(r["metrics"]["recall_at_10"] for r in search_cases), 4) if search_cases else None,
            "latency_p50_ms": round(percentile(all_latency, 50), 3),
            "latency_p95_ms": round(percentile(all_latency, 95), 3),
            "timed_requests": len(all_latency),
            "total_requests": client.requests,
        }
        if report["summary"]["failed"]:
            exit_code = 1
    except Exception as err:  # noqa: BLE001 - report every failure kind
        report["error"] = str(err)
        exit_code = 2
    finally:
        if proc is not None:
            proc.terminate()
            try:
                proc.wait(timeout=20)
            except subprocess.TimeoutExpired:
                proc.kill()
        if exit_code and log_path and log_path.exists():
            tail = log_path.read_text(errors="replace")[-3000:]
            report["server_log_tail"] = tail
        if data_dir and not args.keep_data:
            shutil.rmtree(data_dir, ignore_errors=True)

    text = json.dumps(report, ensure_ascii=False, indent=2)
    if args.report:
        Path(args.report).parent.mkdir(parents=True, exist_ok=True)
        Path(args.report).write_text(text + "\n", encoding="utf-8")
    summary = report.get("summary", {})
    print(f"[{args.impl}] passed {summary.get('passed', 0)}/{summary.get('cases', 0)}"
          f" P@10={summary.get('mean_p_at_10')} Recall@10={summary.get('mean_recall_at_10')}"
          f" p95={summary.get('latency_p95_ms')}ms requests={summary.get('total_requests')}")
    for r in report.get("results", []):
        if not r["pass"]:
            print(f"  FAIL {r['id']}: {'; '.join(r['failures'])}")
    if "error" in report:
        print(f"  ERROR {report['error']}")
        if "server_log_tail" in report:
            print(report["server_log_tail"])
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
