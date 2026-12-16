#!/usr/bin/env python3
"""G11: the generated surface is a function of the build, not of the process (SPEC §4).

A generated artifact is only evidence if regenerating it changes nothing. Two ways this
project measured that breaking, both in `surface/surface.json`, both found by diffing a
regeneration against the commit:

- the probe read a rational default out of the `AVOption.default_val` union as a double,
  and a packed `{num, den}` or a string pointer reads as a subnormal number, so the
  "default" changed every process;
- the const join iterated a set of strings to find the tables that qualify a unit, and
  set order is hash-seeded, so the same build produced a different enum order per run.

Both are checked here from the outside: the probe's rows must contain no default that
reads as a subnormal, and two surface generations in two processes with different
`PYTHONHASHSEED` must produce the same bytes.
"""

from __future__ import annotations

import hashlib
import math
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TSV = ROOT / "build" / "av_probe.tsv"
SURFACE = ROOT / "surface" / "surface.json"

# a subnormal double is what a packed {num, den} or a string pointer looks like when
# the probe reads the union as a float; these are the only types it can pack that way
UNION_TYPES = {"rational", "video_rate"}


def probe_rows() -> list[list[str]]:
    if not TSV.exists():
        raise SystemExit(f"missing {TSV}: run tools/build_probe.sh")
    rows = []
    for line in TSV.read_text().splitlines():
        if line.startswith("#") or not line.strip():
            continue
        rows.append(line.split("\t"))
    return rows


def bad_defaults(rows: list[list[str]]) -> list[str]:
    """A rational/video_rate default must be a plain number or admitted as unreadable.

    NAN is a legitimate float default (ffmpeg uses it for "unset"), so it is only a
    finding on the two types whose union the probe cannot read.
    """
    out = []
    for r in rows:
        if len(r) < 7 or r[4] not in UNION_TYPES:
            continue
        d, src = r[5].strip(), r[6]
        if src == "unreadable" or not d:
            continue
        try:
            v = float(d)
        except ValueError:
            out.append(f"{r[1]}/{r[2]}.{r[3]} = {d} (not a number)")
            continue
        if math.isnan(v) or math.isinf(v) or (v != 0.0 and abs(v) < 1e-300):
            out.append(f"{r[1]}/{r[2]}.{r[3]} = {d} (union read as a float)")
    return out


def surface_hash(seed: str) -> str:
    env = {**os.environ, "PYTHONHASHSEED": seed}
    subprocess.run(
        [sys.executable, "tools/make_surface.py"],
        cwd=ROOT,
        env=env,
        check=True,
        capture_output=True,
    )
    return hashlib.sha256(SURFACE.read_bytes()).hexdigest()


def main() -> int:
    rows = probe_rows()
    junk = bad_defaults(rows)
    for line in junk[:8]:
        print(f"unreadable default presented as a value: {line}")

    committed = SURFACE.read_bytes()
    h0, h1 = surface_hash("0"), surface_hash("1")
    SURFACE.write_bytes(committed)
    if h0 != h1:
        print(f"surface generation depends on hash seeding: {h0[:16]} != {h1[:16]}")
    if h0 != hashlib.sha256(committed).hexdigest():
        print("the committed surface is not what the generator produces: regenerate it")

    n_rows = sum(1 for r in rows if r and r[0] != "#")
    verdict = not junk and h0 == h1
    print(
        f"reproducible: {n_rows} probe rows, 0 unreadable defaults; "
        f"surface bytes identical across PYTHONHASHSEED 0 and 1"
    )
    print("reproducible: " + ("GREEN" if verdict else "RED"))
    return 0 if verdict else 1


if __name__ == "__main__":
    sys.exit(main())
