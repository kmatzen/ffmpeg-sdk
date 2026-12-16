#!/usr/bin/env python3
"""Prove that tools/filters.py binds filter arguments the way ffmpeg binds them (G8).

`-vf scale=640:-2` is w and h, not w and width, because ffmpeg's positional numbering
counts options sharing an AVOption offset as one slot. That is a fact about libavfilter,
and a wrapper that gets it wrong drops a height and produces a 640x0 filter chain that
fails at encode time.

`build/av_probe --bind "<spec>"` prints the dictionary ffmpeg's own graph parser produced
for that string — the answer, from the build. This gate asks tools/filters.py the same
question and compares.

    python3 tools/check_positional.py [--verbose]
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import filters  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
PROBE = ROOT / "build" / "av_probe"

# Shapes people write, plus the alias forms that make a numbering error observable.
CASES = [
    "scale=640:-2",
    "scale=w=640:h=-2",
    "scale=width=640:height=-2",
    "scale=640",
    "fps=10",
    "fps=fps=10",
    "fps=10,scale=640:360",
    "format=yuv420p",
    "format=pix_fmts=yuv420p",
    "yadif=1:-1:0",
    "fade=t=in:st=0:d=1",
    "fade=in:0:30",
    "fade=type=out:start_time=9:duration=1",
    "afade=t=out:st=9:d=1",
    "loudnorm=I=-16:TP=-1.5:LRA=11",
    "loudnorm=I=-16:TP=-1.5:LRA=11:linear=true:print_format=json",
    "color=c=red:s=32x32",
    "transpose=1",
    "crop=100:100:10:10",
    "hstack=inputs=2",
    "overlay=10:10",
    "scale=480:-1:flags=lanczos",
]


def probe_binds(spec: str) -> list[tuple[str, dict]]:
    """[(filter, {written_key: value})] from ffmpeg's own graph parser."""
    p = subprocess.run([str(PROBE), "--bind", spec], capture_output=True, text=True, timeout=60)
    if p.returncode:
        raise SystemExit(f"probe refused {spec!r}: {p.stderr.strip()}")
    out: list[tuple[str, dict]] = []
    for line in p.stdout.splitlines():
        if not line.strip():
            continue
        if line.startswith("  "):
            k, _, v = line.strip().partition("=")
            out[-1][1][k] = v
        else:
            out.append((line.strip(), {}))
    return out


def ours(spec: str) -> list[tuple[str, dict]]:
    return [(p.name, p.options) for p in filters.parse_chain(spec)]


def canon_keys(name: str, written: dict) -> dict:
    """ffmpeg's keys, canonicalised the way the surface spells them."""
    opts = filters.shard(name).get("options", {})
    return {filters.canon(opts, k): v for k, v in written.items()}


TRUE_WORDS = {"1", "true", "yes", "on", "t", "y"}


def as_written(v) -> str:
    """The value as ffmpeg's option dictionary would spell it.

    The probe prints the dictionary the graph parser built, which is *before* a boolean
    is parsed, so `linear=true` reads back as "true" there and as `true` in the IR. Both
    spellings of a boolean mean the same thing; which option an argument binds to does not.
    """
    if v is True:
        return "true"
    if v is False:
        return "false"
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v)


def normalise(opts: dict, key: str, v: str) -> str:
    if opts.get(key, {}).get("type") == "bool":
        return "true" if v.strip().lower() in TRUE_WORDS else "false"
    return v


def main(argv: list[str]) -> int:
    verbose = "--verbose" in argv
    if not PROBE.exists():
        raise SystemExit(f"{PROBE} is missing: run tools/build_probe.sh")
    fails = []
    checked = 0
    for spec in CASES:
        try:
            theirs = [f for f in probe_binds(spec)]
            mine = ours(spec)
        except filters.FilterGap as e:
            fails.append(f"{spec}: this parser refused it: {e}")
            continue
        except SystemExit as e:
            fails.append(str(e))
            continue
        if len(theirs) != len(mine):
            fails.append(f"{spec}: ffmpeg bound {len(theirs)} filters, we bound {len(mine)}")
            continue
        for (tname, twritten), (mname, mopts) in zip(theirs, mine):
            opts = filters.shard(mname).get("options", {})
            want = canon_keys(mname, twritten)
            got = {k: normalise(opts, k, as_written(v)) for k, v in mopts.items()}
            want_s = {k: normalise(opts, k, as_written(v)) for k, v in want.items()}
            checked += len(want_s)
            if want_s != got:
                fails.append(f"{spec} [{mname}]: ffmpeg {want_s} != we {got}")
            elif verbose:
                print(f"ok  {spec} [{mname}] {got} (probe: {tname})")
    print(
        f"positional binding: {checked} arguments over {len(CASES)} filter strings, "
        f"{len(fails)} disagreement(s) with the build"
    )
    for f in fails:
        print(f"FAIL  {f}")
    if fails:
        print("\npositional binding: RED")
        return 1
    print("positional binding: GREEN")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
