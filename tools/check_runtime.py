#!/usr/bin/env python3
"""Prove the typed runtime against captured ffmpeg output: SPEC.md §10 (P1).

    python3 tools/check_runtime.py

The runtime is two promises: a progress stream parses into typed fields, and a failed run
names what it rejected. Both are checked against real output from the pinned build, so
neither promise rests on what someone remembered ffmpeg saying.

  E1  every key the build emits is admitted by the IR schema, and every field the schema
      promises is seen in a capture (or is declared conditional, with the reason)
  E2  every captured failure classifies to the class its capture declares
  E3  no captured failure falls through to the generic catch-all
  E4  the token a person acts on is the token ffmpeg named (or, where ffmpeg names none,
      the argv value that caused it)
  E5  both runs in single-digit milliseconds — this is the pre-flight check
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(ROOT := Path(__file__).resolve().parent.parent))
import census  # noqa: E402
from runtime import errors, progress  # noqa: E402

FIX = ROOT / "runtime" / "fixtures"

# Fields the schema admits that a plain encode does not emit. Each names when it appears,
# so the list is a claim a person can falsify, not a place to hide a stale field.
CONDITIONAL_FIELDS = {
    "time_pos": "emitted by muxers that track an output byte position per segment "
    "(e.g. HLS); a single-file encode never prints it",
}


def check_progress(manifest: dict) -> list[str]:
    fails = []
    patterns = progress.field_patterns()
    schema_fields = json.loads(progress.SCHEMA.read_text())["$defs"]["progress"]["properties"][
        "fields"
    ]["items"]["enum"]
    emitted: set[str] = set()
    for name in manifest["progress"]:
        text = (FIX / f"{name}.progress.txt").read_text()
        try:
            events = progress.parse(text)
        except progress.ProgressSchemaError as e:
            fails.append(f"E1 {name}: {e}")
            continue
        if not events:
            fails.append(f"E1 {name}: no stats blocks parsed")
        emitted |= {ln.split("=")[0] for ln in text.splitlines() if "=" in ln}
        last = events[-1]
        if not last.done:
            fails.append(f"E1 {name}: the last block is not progress=end")
        if last.frame is None or last.out_time_us is None:
            fails.append(f"E1 {name}: the terminal event lost frame or out_time_us")
    for key in sorted(emitted):
        if not progress._admits(patterns, key):
            fails.append(
                f"E1 {key}: the build emits it and the IR schema refuses it "
                "(progress.fields is stale)"
            )
    for f in schema_fields:
        literal = ".*" not in f
        if literal and f not in emitted and f != "progress" and f not in CONDITIONAL_FIELDS:
            fails.append(
                f"E1 {f}: the schema promises it, no capture shows it, and it "
                "is not declared conditional"
            )
    return fails


def check_errors(manifest: dict) -> list[str]:
    fails = []
    for name, spec in manifest["failures"].items():
        text = (FIX / f"{name}.stderr.txt").read_text()
        if spec["rc"] == 0:
            fails.append(
                f"E2 {name}: declared a failure, the command exited 0 — this "
                "is not a failure fixture and the classifier has nothing to do"
            )
            continue
        rep = errors.classify(text, spec["args"])
        if spec["class"] not in rep.classes():
            fails.append(
                f"E2 {name}: expected {spec['class']}, got {rep.classes()} "
                f"from {rep.primary.message!r}"
            )
            continue
        if "ffmpeg_error" in rep.classes():
            fails.append(f"E3 {name}: fell through to the generic class")
        finding = next(f for f in rep.findings if f.cls == spec["class"])
        quoted = spec["token"] in text
        if quoted and finding.token and spec["token"] not in finding.token:
            fails.append(
                f"E4 {name}: ffmpeg quotes {spec['token']!r}, the runtime "
                f"reported {finding.token!r}"
            )
        if not quoted and finding.token != spec["token"]:
            fails.append(
                f"E4 {name}: ffmpeg quotes no name, so the token must come from "
                f"argv: expected {spec['token']!r}, got {finding.token!r}"
            )
        if not finding.hint or not finding.ir_path:
            fails.append(f"E4 {name}: the finding names no IR path to fix")
    return fails


def check_cost() -> tuple[list[str], float, float]:
    fails = []
    t0 = time.perf_counter()
    for name in json.loads((FIX / "manifest.json").read_text())["failures"]:
        errors.classify((FIX / f"{name}.stderr.txt").read_text(), [])
    err_ms = (time.perf_counter() - t0) * 1000 / 9
    text = (FIX / "encode-progress.progress.txt").read_text()
    t0 = time.perf_counter()
    for _ in range(20):
        progress.parse(text)
    prog_ms = (time.perf_counter() - t0) * 1000 / 20
    if err_ms > 10:
        fails.append(f"E5 classify costs {err_ms:.2f} ms, budget 10 ms")
    if prog_ms > 10:
        fails.append(f"E5 progress parse costs {prog_ms:.2f} ms, budget 10 ms")
    return fails, err_ms, prog_ms


def main(argv: list[str]) -> int:
    if not (FIX / "manifest.json").exists():
        print("no fixtures: run tools/capture_runtime.py first")
        return 1
    manifest = json.loads((FIX / "manifest.json").read_text())
    fails: list[str] = []
    live = census.snapshot(None)["census_fingerprint"]
    if manifest["build"]["census_fingerprint"] != live:
        fails.append(
            "E4 fixtures were captured against a different build "
            f"({manifest['build']['ffmpeg']} / "
            f"{manifest['build']['census_fingerprint']}); re-run "
            "tools/capture_runtime.py"
        )
    fails += check_progress(manifest)
    fails += check_errors(manifest)
    cost_fails, err_ms, prog_ms = check_cost()
    fails += cost_fails
    for f in fails:
        print(f"FAIL  {f}")
    if fails:
        print(f"\nruntime: RED ({len(fails)} failures)")
        return 1
    print(
        f"runtime  {len(manifest['failures'])} captured failures classified, "
        f"{len(manifest['progress'])} progress streams typed; "
        f"classify {err_ms:.2f} ms, progress {prog_ms:.2f} ms"
    )
    print("runtime: GREEN")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
