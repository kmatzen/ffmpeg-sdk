#!/usr/bin/env python3
"""Prove the run plan (G9): one IR, the sequence ffmpeg needs, typed progress, typed failure.

`-pass 2` is the second half of a command, not a command. This gate asks the runner what
it would execute, runs it for real against a fixture, and compares the result with the
two commands a person types by hand — because the SDK's whole claim is that its
orchestration is what the CLI does, not an approximation of it.

    python3 tools/check_run.py
"""

from __future__ import annotations

import hashlib
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for p in (ROOT, ROOT / "tools", ROOT / "runtime"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import byte_identity as bi  # noqa: E402  (fixture builder)
import ir_roundtrip as rt  # noqa: E402
import run as runner  # noqa: E402

FAILS: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"{'ok  ' if ok else 'FAIL'} {name}{'' if ok else ': ' + detail}")
    if not ok:
        FAILS.append(name)


def sh(argv: list[str], cwd: Path) -> subprocess.CompletedProcess:
    return subprocess.run(argv, cwd=str(cwd), capture_output=True, text=True, timeout=300)


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:16]


def ir_of(argv: list[str]):
    ir, gaps = rt.parse(argv)
    return ir, gaps


def main() -> int:
    bi.build_fixtures()
    clip = str(bi.BUILD / "in.mp4")
    two_pass = [
        "-i",
        clip,
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-b:v",
        "200k",
        "-pass",
        "2",
        "-an",
        "out.mp4",
    ]

    ir, gaps = ir_of(two_pass)
    with tempfile.TemporaryDirectory() as td:
        runs = runner.plan(ir, td)
        check("plan splits a two-pass IR into two invocations", len(runs) == 2, f"{len(runs)} runs")

        def pass_of(argv):
            hits = [i for i, t in enumerate(argv) if t.split(":", 1)[0] == "-pass"]
            return argv[hits[0] + 1] if hits else None

        p1, p2 = pass_of(runs[0]), pass_of(runs[1])
        check("pass numbers run 1 then 2", (p1, p2) == ("1", "2"), f"{p1},{p2}")
        check(
            "the plan changes nothing else",
            [t for t in runs[0] if t != "1"] == [t for t in runs[1] if t != "2"],
            " ".join(runs[0]),
        )

    logs_before = set(Path.cwd().glob("*2pass*"))
    with tempfile.TemporaryDirectory() as td:
        events: list = []
        receipt = runner.run(ir, workdir=td, on_progress=events.append)
        out = Path(td) / "out.mp4"
        check(
            "the runner encodes",
            receipt.ok,
            f"codes={receipt.exit_codes} {getattr(receipt.report, 'summary', '')}",
        )
        check("the output exists", out.exists(), str(out))
        check(
            "progress arrived typed",
            len(events) >= 1 and isinstance(events[-1].out_time_us, int) and events[-1].speed,
            f"{len(events)} events",
        )
        check("the receipt names the file it made", receipt.files == [str(out)], str(receipt.files))
        check(
            "the pass logs land in the run directory, not the caller's cwd",
            any("2pass" in p.name for p in Path(td).iterdir())
            and set(Path.cwd().glob("*2pass*")) == logs_before,
            str([p.name for p in Path(td).iterdir()]),
        )

    with tempfile.TemporaryDirectory() as sdk, tempfile.TemporaryDirectory() as hand:
        runner.run(ir, workdir=sdk)
        typed = [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-i",
            clip,
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-b:v",
            "200k",
            "-pass",
            "1",
            "-an",
            "-y",
            "out.mp4",
        ]
        sh(typed, Path(hand))
        sh(typed[:-3] + ["-pass", "2", "-an", "-y", "out.mp4"], Path(hand))
        a, b = Path(sdk) / "out.mp4", Path(hand) / "out.mp4"
        check(
            "two-pass parity with the commands a person types",
            a.exists() and b.exists() and sha(a) == sha(b),
            f"sdk={sha(a) if a.exists() else '-'} hand={sha(b) if b.exists() else '-'}",
        )

    bad, _ = ir_of(["-i", clip, "-c:v", "rawvideo", "out.mp4"])
    with tempfile.TemporaryDirectory() as td:
        receipt = runner.run(bad, workdir=td)
        check("a refused encode reports failure", not receipt.ok, f"codes={receipt.exit_codes}")
        check(
            "the report names the reason",
            receipt.report is not None and bool(getattr(receipt.report, "findings", [])),
            str(receipt.report),
        )
        check(
            "the exit code survives",
            receipt.exit_codes[-1] not in (0, None),
            str(receipt.exit_codes),
        )
        check("no output file is claimed", receipt.files == [], str(receipt.files))
        check(
            "the half-written file is named as partial",
            len(receipt.partial) == 1,
            str(receipt.partial),
        )

    print(f"run plan: {len(FAILS)} failure(s)")
    print("run plan: " + ("RED" if FAILS else "GREEN"))
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
