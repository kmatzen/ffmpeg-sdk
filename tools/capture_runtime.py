#!/usr/bin/env python3
"""Capture what ffmpeg really says, so the typed runtime is fitted to facts.

    python3 tools/capture_runtime.py [--check]

P1 promises typed progress and typed errors. Neither can be written from memory:
`-progress` field names, the exact wording of a refusal, and the token ffmpeg quotes
all belong to the pinned build. Every fixture here is real output from the same build
the census reads, and the gates re-run the commands to prove the fixtures still match.

Fixtures stay small and machine-free: the harness rewrites its own temp paths and the
build's version numbers before writing, so a fixture is a fact about ffmpeg, not about
this laptop.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import census  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
FIX = ROOT / "runtime" / "fixtures"
IN = "in.mp4"
OUT = "out.mp4"

# Each failure is a command a person really types, and the class the runtime must name.
FAILURES = [
    ("unknown-encoder", ["-i", IN, "-c:v", "libx2644", "-y", OUT], "unknown_encoder", "libx2644"),
    ("unknown-filter", ["-i", IN, "-vf", "scal=1920:1080", "-y", OUT], "unknown_filter", "scal"),
    ("missing-input", ["-i", "nosuchfile.mp4", "-y", OUT], "missing_input", "nosuchfile.mp4"),
    (
        "unknown-option",
        ["-nosuchoption", "1", "-i", IN, "-y", OUT],
        "unknown_option",
        "-nosuchoption",
    ),
    ("bad-duration", ["-i", IN, "-ss", "12x34", "-y", OUT], "bad_value", "12x34"),
    ("unmapped-stream", ["-i", IN, "-map", "5:v", "-y", OUT], "no_matching_stream", "5:v"),
    (
        "bad-pix-fmt",
        ["-i", IN, "-pix_fmt", "nosuchfmt", "-y", OUT],
        "unknown_pixel_format",
        "nosuchfmt",
    ),
    (
        "unlabelled-pad",
        ["-i", IN, "-filter_complex", "[0:v]scale=160:120[bad]", "-map", "[bad2]", "-y", OUT],
        "unknown_label",
        "bad2",
    ),
    (
        "missing-filter",
        ["-i", IN, "-vf", "drawtext=text=hi:fontfile=/nope", "-y", OUT],
        "unknown_filter",
        "drawtext",
    ),
    (
        "codec-in-container",
        ["-i", IN, "-c:v", "rawvideo", "-an", "-f", "mp4", "-y", OUT],
        "codec_incompatible",
        "rawvideo",
    ),
]

PROGRESS = [
    (
        "encode-progress",
        [
            "-i",
            IN,
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-c:a",
            "aac",
            "-progress",
            "pipe:1",
            "-nostats",
            "-y",
            OUT,
        ],
    ),
    ("copy-progress", ["-i", IN, "-c", "copy", "-progress", "pipe:1", "-nostats", "-y", OUT]),
]


def scrub(text: str, tmp: Path) -> str:
    text = text.replace(str(tmp) + "/", "").replace(str(tmp), "<tmp>")
    text = re.sub(r"\b\d{4}-\d\d-\d\d\d?[\d:.]*\b", "<date>", text)
    # Allocator addresses change every run, so they would make the byte-count check
    # flaky and hide the real question, which is whether the wording changed.
    text = re.sub(r"@ 0x[0-9a-f]+", "@ <addr>", text)
    return re.sub(r"\b0x[0-9a-f]{6,}\b", "<addr>", text)


def run(args: list[str], tmp: Path) -> tuple[int, str, str]:
    p = subprocess.run(
        ["ffmpeg", "-hide_banner", "-nostdin", *args],
        cwd=tmp,
        capture_output=True,
        text=True,
        timeout=180,
    )
    return p.returncode, scrub(p.stdout, tmp), scrub(p.stderr, tmp)


def make_fixture(tmp: Path) -> bool:
    rc, _, err = run(
        [
            "-f",
            "lavfi",
            "-i",
            "testsrc=size=320x240:rate=25:duration=2",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=48000:duration=2",
            "-shortest",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-c:a",
            "aac",
            "-y",
            IN,
        ],
        tmp,
    )
    if rc:
        print(f"fixture encode failed:\n{err[-500:]}")
    return rc == 0


# ffmpeg's progress stream carries the clock: `speed=` is throughput, and its
# 3-significant-figure rounding changes when the box is busy. The gate compares the
# words the build says, and the clock is not one of them; `runtime/progress.py` types
# these fields, so a fixture that required them to repeat would redden on load.
CLOCK = {"speed", "bitrate", "fps", "out_time", "out_time_ms", "out_time_us"}


def fix_clock(text: str) -> str:
    out = []
    for line in text.splitlines():
        # Human-readable stderr stats include wall time alongside media time.
        if line.startswith("frame="):
            line = re.sub(r" elapsed=\d+:\d{2}:\d{2}\.\d+(?=\s*$)", " elapsed=<clock>", line)
        key, sep, _ = line.partition("=")
        out.append(f"{key}=<clock>" if sep and key in CLOCK else line)
    return "\n".join(out) + "\n"


def capture(write: bool = True) -> tuple[dict, dict]:
    """Run the capture commands.

    `write=False` keeps the texts in memory for `--check`, so a check cannot move the
    baseline it claims to compare against. The old version wrote on every `--check`.
    """
    tmp = Path(tempfile.mkdtemp(prefix="ffcapture-"))
    manifest = {"build": {}, "failures": {}, "progress": {}}
    texts: dict[str, str] = {}
    try:
        if not make_fixture(tmp):
            raise SystemExit("cannot build the fixture clip; cannot capture")
        for name, args, cls, token in FAILURES:
            rc, out, err = run(args, tmp)
            texts[f"{name}.stderr.txt"] = err
            if write:
                (FIX / f"{name}.stderr.txt").write_text(err)
            manifest["failures"][name] = {
                "args": args,
                "rc": rc,
                "class": cls,
                "token": token,
                "bytes": len(err),
            }
        for name, args in PROGRESS:
            rc, out, err = run(args, tmp)
            texts[f"{name}.progress.txt"] = out
            if write:
                (FIX / f"{name}.progress.txt").write_text(out)
            manifest["progress"][name] = {"args": args, "rc": rc, "lines": len(out.splitlines())}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    snap = census.snapshot(None)
    manifest["build"] = {
        "ffmpeg": snap["build"]["ffmpeg_version"],
        "census_fingerprint": snap["census_fingerprint"],
    }
    return manifest, texts


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument(
        "--check", action="store_true", help="re-capture in memory and fail if a fixture drifted"
    )
    a = ap.parse_args(argv)
    FIX.mkdir(parents=True, exist_ok=True)
    manifest, texts = capture(write=not a.check)
    path = FIX / "manifest.json"
    if a.check:
        committed = json.loads(path.read_text()) if path.exists() else {}
        fails = []
        for group in ("failures", "progress"):
            for name in manifest[group]:
                old = committed.get(group, {}).get(name)
                if old is None:
                    fails.append(f"{group}/{name}: no committed capture")
                elif old["rc"] != manifest[group][name]["rc"]:
                    fails.append(
                        f"{group}/{name}: exit code {old['rc']} -> "
                        f"{manifest[group][name]['rc']}"
                    )
        for file, fresh in sorted(texts.items()):
            prior = (FIX / file).read_text() if (FIX / file).exists() else None
            if prior is None:
                fails.append(f"{file}: no committed fixture")
                continue
            # Scrub both sides: allocator addresses and temp paths are not "the words",
            # and the committed fixtures were captured before this normalisation existed.
            now = fix_clock(scrub(fresh, Path("<tmp>")))
            was = fix_clock(scrub(prior, Path("<tmp>")))
            if now != was:
                d = next(
                    (
                        f"      - {x!r} -> {y!r}"
                        for x, y in zip(now.splitlines(), was.splitlines())
                        if x != y
                    ),
                    "      (the line count changed)",
                )
                fails.append(f"{file}: the build's words changed" + d)
        if (
            committed.get("build", {}).get("census_fingerprint")
            != manifest["build"]["census_fingerprint"]
        ):
            fails.append(
                "fixtures were captured against a different build "
                f"({committed.get('build', {}).get('ffmpeg')} vs "
                f"{manifest['build']['ffmpeg']}): re-capture"
            )
        for f in fails:
            print(f"FAIL  {f}")
        print(
            "runtime fixtures: GREEN  (check: the build still says the same words)"
            if not fails
            else f"\nruntime fixtures: RED ({len(fails)})"
        )
        return 1 if fails else 0
    path.write_text(json.dumps(manifest, indent=2) + "\n")
    print(
        f"captured {len(manifest['failures'])} failures, "
        f"{len(manifest['progress'])} progress streams against "
        f"{manifest['build']['ffmpeg']} -> {FIX.relative_to(ROOT)}/"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
