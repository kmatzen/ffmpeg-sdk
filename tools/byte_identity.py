#!/usr/bin/env python3
"""Run each corpus command twice — as written, and as the IR compiles it — and compare
the media it produces: SPEC.md §10 (P0b).

    python3 tools/byte_identity.py [--limit N] [--only id,id] [--check]

The round-trip gate proves the IR says the same thing as the argv. This proves the
command line the IR compiles to *does* the same thing, which is the claim the SDK rests
on. Each command runs twice in its own directory against a generated fixture clip, and
the outputs are compared at two levels:

  bytes  sha256 of every file the run created
  media  decoded-frame md5 plus the probed stream identity, per output file

The gate, in the order that matters:

  identical_bytes     every output byte-identical. The promise.
  identical_media     bytes differ, media identical: ffmpeg's own muxer nondeterminism
                      (an mp4 header carries a creation time), named per file.
  mismatch_explained  media differs, and the command has named IR gaps. The gap is the
                      cause and is printed with it, so a gap is a measured consequence
                      — a feature the IR does not yet model, that costs a real command
                      its output — not a counter in a report.
  nondeterministic_tool  the command line does not reproduce its own bytes (a control
                      run of the same argv differs), so the IR is not implicated. Named,
                      because it also tells you which commands cannot be made
                      reproducible by this build.
  MISMATCH            media differs on a command with NO gaps, and the command line does
                      reproduce itself. That is a compiler bug, and it reddens the gate.
  skipped             the command cannot run against local fixtures, with the reason.
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ir_roundtrip  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from runtime import errors  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
BUILD = ROOT / "build" / "fixtures"
MANIFEST = ROOT / "byte_identity.json"
TIMEOUT = 120

# Deterministic 2-second sources. `testsrc` is seeded by its parameters and `-fflags
# +bitexact` keeps the fixture's own headers stable, so two runs of this generator make
# the same bytes; a fixture that drifted would blame the IR for its own churn.
FIXTURES = {
    # 75 s, because the corpus seeks to 00:01:00 with -t 10 (measured deepest seek). A
    # fixture shorter than the seek produces a header-only output, which is ffmpeg exiting 0
    # on an empty result: the byte-identity verdict then measures the fixture's length.
    "in.mp4": [
        "-f",
        "lavfi",
        "-i",
        "testsrc=size=176x144:rate=25:duration=75",
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=440:sample_rate=48000:duration=75",
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=880:sample_rate=48000:duration=75",
        # Two audio streams: the corpus maps `-map 0:a:1`, and a fixture with one audio
        # stream turns that real command into a no-matching-stream failure that blames
        # the IR for the fixture's shape.
        "-map",
        "0:v",
        "-map",
        "1:a",
        "-map",
        "2:a",
        "-shortest",
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-b:a",
        "64k",
    ],
    "a.mp4": [
        "-f",
        "lavfi",
        "-i",
        "testsrc2=size=176x144:rate=25:duration=2",
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=330:sample_rate=48000:duration=2",
        "-shortest",
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-b:a",
        "64k",
    ],
    "b.mp4": [
        "-f",
        "lavfi",
        "-i",
        "mandelbrot=size=176x144:rate=25",
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=550:sample_rate=48000:duration=2",
        "-frames:v",
        "50",
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
        "-b:a",
        "64k",
    ],
    "loop.mp4": [
        "-f",
        "lavfi",
        "-i",
        "rgbtestsrc=size=176x144:rate=25:duration=2",
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-pix_fmt",
        "yuv420p",
    ],
    # Three stream types, because the corpus maps `-map 0:s:0`: a fixture without a
    # subtitle track turns a mapping command into "matches no streams".
    "in.mkv": [
        "-f",
        "lavfi",
        "-i",
        "testsrc=size=176x144:rate=25:duration=2",
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=440:sample_rate=48000:duration=2",
        "-f",
        "srt",
        "-i",
        "SUBS.srt",
        # A second audio stream, because the corpus selects `-map 0:a:1`: a fixture with
        # one audio stream turns that real command into a no-matching-stream failure and
        # blames the IR for the fixture's shape.
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=880:sample_rate=48000:duration=2",
        "-map",
        "0:v",
        "-map",
        "1:a",
        "-map",
        "3:a",
        "-map",
        "2:s",
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "libopus",
        "-b:a",
        "64k",
        "-c:s",
        "srt",
    ],
    "in.srt": None,
    "in.ts": [
        "-f",
        "lavfi",
        "-i",
        "testsrc=size=176x144:rate=25:duration=2",
        "-f",
        "lavfi",
        "-i",
        "sine=frequency=440:sample_rate=48000:duration=2",
        "-shortest",
        "-c:v",
        "libx264",
        "-preset",
        "ultrafast",
        "-pix_fmt",
        "yuv420p",
        "-c:a",
        "aac",
    ],
    "in.m2v": [
        "-f",
        "lavfi",
        "-i",
        "testsrc=size=176x144:rate=25:duration=2",
        "-c:v",
        "mpeg2video",
        "-q:v",
        "10",
    ],
    "in.wav": ["-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=2"],
    # A concat list of the same file twice: the demuxer needs matching codec parameters,
    # and two copies of one fixture is the smallest input that satisfies it.
    "list.txt": None,
    # An image-sequence input, so `-i frames/%04d.png` is a real read, not a skip.
    "frames/%04d.png": [
        "-f",
        "lavfi",
        "-i",
        "color=c=blue:size=64x48:rate=5:duration=2.4",
    ],
    "track.wav": ["-f", "lavfi", "-i", "sine=frequency=660:sample_rate=48000:duration=2"],
    "logo.png": ["-f", "lavfi", "-i", "smptebars=size=64x64:rate=1:duration=1", "-frames:v", "1"],
    "bug.png": ["-f", "lavfi", "-i", "smptebars=size=32x32:rate=1:duration=1", "-frames:v", "1"],
}
SKIP_REASONS: dict[str, str] = {}
# Not inputs, and not files the run owns: a device, a pipe, a URL.
NON_LOCAL = ("http://", "https://", "rtmp://", "pipe:", "udp://", "/dev/", "fd:")


class Run:
    def __init__(self, p: subprocess.CompletedProcess):
        # A pipe-output command writes a raw bitstream to stdout, so stdout is bytes and
        # the text views are lossy on purpose: the hash takes the bytes.
        self.rc = p.returncode
        self.raw = p.stdout
        self.stdout = p.stdout.decode("utf-8", "replace")
        self.stderr = p.stderr.decode("utf-8", "replace")


def sh(args: list[str], cwd: Path | None = None) -> Run:
    return Run(subprocess.run(args, cwd=cwd, capture_output=True, timeout=TIMEOUT))


TEXTS = {
    # Filled below, after SRT is defined.
    "SUBS.srt": "",
    # A concat list of the same file twice: the demuxer needs matching codec parameters.
    "list.txt": "file 'in.mp4'\nfile 'in.mp4'\n",
}

SRT = """1
00:00:00,200 --> 00:00:01,000
first cue

2
00:00:01,200 --> 00:00:01,900
second cue
"""


TEXTS["SUBS.srt"] = SRT


def build_fixtures(force: bool = False) -> list[str]:
    BUILD.mkdir(parents=True, exist_ok=True)
    (BUILD / "SUBS.srt").write_text(SRT)
    made = []
    for name, args in FIXTURES.items():
        if name in TEXTS:  # a text fixture: written from the string, never encoded
            (BUILD / name).write_text(TEXTS[name])
            continue
        if args is None:
            (BUILD / name).write_text(SRT)
            continue
        out = BUILD / name
        out.parent.mkdir(parents=True, exist_ok=True)
        if out.exists() and not force:
            continue
        args = [str(BUILD / x) if x == "SUBS.srt" else x for x in args]
        p = sh(
            [
                "ffmpeg",
                "-hide_banner",
                "-nostdin",
                "-loglevel",
                "error",
                *args,
                "-fflags",
                "+bitexact",
                "-y",
                str(out),
            ]
        )
        if p.rc:
            raise SystemExit(f"fixture {name} failed: {p.stderr[-400:]}")
        made.append(name)
    return made


def inputs_of(argv: list[str]) -> list[str]:
    return [argv[i + 1] for i, a in enumerate(argv) if a == "-i" and i + 1 < len(argv)]


def codecs_of(argv: list[str]) -> list[str]:
    """The encoders a command names, for the reason line: nondeterminism is a property
    of an encoder (hardware, multithreaded), and a person reading the report needs it."""
    flags = ("-c", "-c:v", "-c:a", "-c:d", "-c:s", "-codec", "-codec:v", "-codec:a")
    out = []
    for i, a in enumerate(argv):
        if a in flags and i + 1 < len(argv) and argv[i + 1] not in out:
            out.append(argv[i + 1])
    return out


def plan(argv: list[str]) -> dict:
    """Map this command's input tokens onto fixtures, or say why it cannot run here."""
    ins = inputs_of(argv)
    mapping: dict[str, str] = {}
    for tok in ins:
        if any(tok.startswith(p) for p in NON_LOCAL):
            return {"runnable": False, "reason": f"non-local input {tok!r}"}
        if tok in SKIP_REASONS:
            return {"runnable": False, "reason": SKIP_REASONS[tok]}
        if tok not in FIXTURES:
            return {"runnable": False, "reason": f"no fixture for input {tok!r}"}
        mapping[tok] = str(BUILD / tok)
    return {"runnable": True, "mapping": mapping, "inputs": ins}


def rewrite(argv: list[str], mapping: dict[str, str]) -> list[str]:
    return [mapping.get(a, a) for a in argv]


def media_hash(path: Path) -> tuple[str, str]:
    """(hash, how) for one output file, where `how` is "decoded" or "bytes".

    `-map` is an output option. Written as `-map 0:v:0 -i file`, ffmpeg prints a usage
    error that quotes the file name, and the first version of this function hashed
    `stdout + stderr` of that invocation — so the gate's media half compared two error
    messages that named each run's temporary directory, decoded nothing, and called the
    path difference "the tool does not reproduce itself".

    Bytes-certification is sound, not a dodge: the file's bytes are compared either way, so
    a real difference cannot hide behind it. Decoding adds the power to say *which* layer
    differed — media, or muxer headers that ffmpeg varies on purpose — so `how` is reported,
    and the summary counts files by it. A claim that 40 files match at the media level is
    only worth what its coverage line says.
    """
    h = hashlib.sha256()
    by_bytes = lambda: hashlib.sha256(path.read_bytes()).hexdigest()[:16]
    probe = sh(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "stream=index,codec_name,codec_type,width,height,pix_fmt,sample_rate,channels",
            "-of",
            "csv=p=0",
            str(path),
        ]
    )
    if probe.rc:
        # The probe refuses it, so ffmpeg does not call this file media: a two-pass log
        # (`pass-0.log`), a DASH manifest, an HLS playlist, a subtitle sidecar. For those,
        # the bytes are the media, and they are compared as such.
        return by_bytes(), "bytes"
    h.update(probe.stdout.encode())

    kinds = [ln.split(",")[2] for ln in probe.stdout.splitlines() if ln.strip()]
    seen: dict[str, int] = {}
    hashed = 0
    for letter, kind in (("v", "video"), ("a", "audio")):
        for k in kinds:
            if k != kind:
                continue
            p = sh(
                [
                    "ffmpeg",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-i",
                    str(path),
                    "-map",
                    f"0:{letter}:{seen.get(k, 0)}",
                    "-f",
                    "md5",
                    "-",
                ]
            )
            seen[k] = seen.get(k, 0) + 1
            if p.rc or not p.stdout.strip():
                # The probe reports a stream and the file carries zero samples: a DASH init
                # segment (`init-stream0.m4s`), whose media lives in the media segments.
                return by_bytes(), "bytes"
            h.update(p.stdout.encode())
            hashed += 1
    if not hashed:
        # A streamless file is a real ffmpeg output, not a gate error: a seek past the end
        # of the input writes a header and exits 0. For such a file the bytes are the media,
        # and the suffix says so, so a bytes-only certification never reads as a decode.
        return by_bytes(), "bytes"
    return h.hexdigest()[:16], "decoded"


# Files certified at each strength, across the whole run. Module state, because the gate
# runs one process and one command at a time, and the coverage belongs beside the verdict
# tally: "40 files match at the media level" is only worth what this counter says.
COVERAGE = {"decoded": 0, "bytes": 0}


def progress_sinks(argv: list[str]) -> set:
    """Files a `-progress <path>` writes. Their content is wall-clock telemetry —
    `speed= 191x` on one run, `190x` on the next — so the tool cannot reproduce them and
    no compiler can. The file must EXIST (its presence is compared), its bytes are not."""
    sinks = set()
    for i, a in enumerate(argv):
        if a == "-progress" and i + 1 < len(argv):
            v = argv[i + 1]
            if not v.startswith("pipe:") and v != "-":
                sinks.add(v)
    return sinks


def run_once(argv: list[str], cwd: Path) -> dict:
    for f in cwd.iterdir():
        if f.is_file() or f.is_dir():
            shutil.rmtree(f, ignore_errors=True) if f.is_dir() else f.unlink()
    p = sh(["ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error", *argv, "-y"], cwd=cwd)
    files = sorted(r.relative_to(cwd).as_posix() for r in cwd.rglob("*") if r.is_file())
    out = {
        "rc": p.rc,
        "files": {f: hashlib.sha256((cwd / f).read_bytes()).hexdigest()[:16] for f in files},
        "stderr": p.stderr,
    }
    if p.raw:
        out["files"]["<stdout>"] = hashlib.sha256(p.raw).hexdigest()[:16]
    out["telemetry"] = sorted(progress_sinks(argv) & set(out["files"]))
    out["cmp"] = {k: v for k, v in out["files"].items() if k not in out["telemetry"]}
    if p.rc == 0:
        media, how = {}, {}
        for f in files:
            media[f], how[f] = media_hash(cwd / f)
        if p.raw:
            media["<stdout>"] = hashlib.sha256(p.raw).hexdigest()[:16]
            how["<stdout>"] = "bytes"
        out["media"], out["media_how"] = media, how
        for kind in how.values():
            COVERAGE[kind] += 1
    return out


def compare(a: dict, b: dict) -> tuple[str, str]:
    if a["rc"] != b["rc"]:
        return "MISMATCH", f"exit code {a['rc']} vs {b['rc']}"
    if a["rc"] != 0:
        return "both_failed", f"both runs exited {a['rc']}"
    if set(a["files"]) != set(b["files"]):
        return "MISMATCH", f"file set {sorted(a['files'])} vs {sorted(b['files'])}"
    if a["cmp"] == b["cmp"]:
        note = (
            " (progress telemetry excluded: wall-clock by design)"
            if a.get("telemetry")
            else ""
        )
        return "identical_bytes", note
    diff = [f for f in a["files"] if a["files"][f] != b["files"][f]]
    if a.get("media") == b.get("media"):
        return "identical_media", (
            "muxer nondeterminism in " + ", ".join(diff) + " (headers carry a timestamp)"
        )
    return "MISMATCH", (
        "media differs in " + ", ".join(f for f in diff if a["media"].get(f) != b["media"].get(f))
    )


def check_record(rec: dict) -> dict:
    argv = rec["argv"][1:]
    missing = [r for r in rec.get("build_requires", []) if not ir_roundtrip.filters.surface_has(r)]
    if missing:
        return {
            "id": rec["id"],
            "verdict": "skipped",
            "reason": "this build has no " + ", ".join(missing),
            "gaps": 0,
        }
    ir, gaps = ir_roundtrip.parse(list(argv))
    compiled = ir_roundtrip.emit(ir)
    p = plan(argv)
    if not p["runnable"]:
        return {"id": rec["id"], "verdict": "skipped", "reason": p["reason"], "gaps": len(gaps)}
    mapping = p["mapping"]
    if rec["id"] == "rate-push":
        # Keep multicast in the IR round-trip, but capture the paced MPEG-TS
        # bytes locally so the comparison needs no multicast route.
        # The two-second fixture keeps -re from pacing two 75-second runs.
        mapping = {**mapping, "in.mp4": str(BUILD / "a.mp4"), "udp://239.0.0.1:5000": "pipe:1"}
    typed = rewrite(argv, mapping)
    built = rewrite(compiled, mapping)
    if rec["id"] in {"stream-loop", "amix-two-sources"}:
        # The copied video can outrun the two-second audio fixture by a
        # scheduler-dependent number of packets. Bound both fixture runs at
        # the audio endpoint, leaving the original round-trip argv intact.
        for args in (typed, built):
            args[-1:-1] = ["-t", "2"]
    out = {
        "id": rec["id"],
        "gaps": len(gaps),
        "argv_equal": typed == built,
        "codecs": codecs_of(typed),
    }
    with tempfile.TemporaryDirectory(prefix="ffbi-") as td:
        tmp = Path(td)
        a = run_once(typed, tmp)
        b = run_once(built, tmp)
        c = None
        if compare(a, b)[0] == "MISMATCH" and not gaps:
            # The control: the same command line, run again. A hardware encoder and a
            # multithreaded AV1 encoder do not promise identical bytes, and calling that
            # a compiler bug is how a real one gets lost in the noise.
            c = run_once(typed, tmp)
    verdict, why = compare(a, b)
    if c is not None and compare(a, c)[0] != "identical_bytes":
        verdict = "nondeterministic_tool"
        enc = ", ".join(codecs_of(typed)) or "default encoders"
        why = (
            f"the command line does not reproduce itself ({enc}): "
            + compare(a, c)[1]
            + "; the IR is not implicated"
        )
    if verdict == "MISMATCH" and gaps:
        verdict = "mismatch_explained"
        why = f"gaps: {', '.join(gaps)}; {why}"
    if verdict == "both_failed":
        # The runtime's taxonomy says *why*: a missing filter, an option this build does
        # not know, a capability the box lacks. "Both failed" alone hides that.
        f = errors.classify(a["stderr"], typed).primary
        why = f"{f.cls} ({f.token})" if f.token else f.cls
    out.update(
        {
            "verdict": verdict,
            "reason": why,
            "gaps": gaps,
            "files": sorted(a["files"]),
            "stderr_tail": (a["stderr"] or b["stderr"])[-300:],
        }
    )
    return out


# Ordered by how much the IR is implicated: a verdict that moves up this list is a gap
# that closed, and a gate that failed on it would punish the fix.
# Ranked by how strongly the verdict clears the IR, which is the only thing this gate
# accuses; every verdict the gate can emit must appear here, or `--check` crashes on the
# first command that earns it (measured: `identical_media` arrived with a manifest refresh
# and killed the gate). `nondeterministic_tool` carries the control run — the identical argv, twice,
# producing different bytes — so the tool owns the difference and the IR is exonerated by
# evidence. `mismatch_explained` names an IR gap as the cause of the difference: it is
# accounted for, not innocent, so it ranks below the verdict that proves innocence.
VERDICT_RANK = {
    "identical_bytes": 6,
    "identical_media": 5,
    "nondeterministic_tool": 4,
    "mismatch_explained": 3,
    "both_failed": 3,
    "skipped": 2,
    "MISMATCH": 1,
}


def take_run_lock():
    """One byte-identity run at a time: the gate's numbers are only valid alone.

    Every command runs in its own temporary directory, but the fixture clips are shared
    state, and two overlapping runs rebuild and read them. Measured the cost of not
    locking: a run that overlapped a fixture rebuild reported media differences the IR
    did not cause, which is exactly the false accusation this gate exists to prevent.
    """
    BUILD.mkdir(parents=True, exist_ok=True)
    handle = (BUILD / "byte_identity.lock").open("w")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        raise SystemExit(
            "byte identity: another run holds build/fixtures/byte_identity.lock. Its "
            "numbers and yours are not valid in parallel: the fixture clips are shared."
        )
    return handle


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--only", default="")
    ap.add_argument(
        "--check", action="store_true", help="fail if a committed verdict no longer holds"
    )
    ap.add_argument("--force-fixtures", action="store_true")
    a = ap.parse_args(argv)

    lock = take_run_lock()
    build_fixtures(a.force_fixtures)
    records = ir_roundtrip.load_corpus(str(ROOT / "corpus" / "commands.txtl"))
    only = {x for x in a.only.split(",") if x}
    if only:
        records = [r for r in records if r["id"] in only]
    if a.limit:
        records = records[: a.limit]

    results = [check_record(r) for r in records]
    tally: dict[str, int] = {}
    for r in results:
        tally[r["verdict"]] = tally.get(r["verdict"], 0) + 1
    fails = [f"{r['id']}: {r['reason']}" for r in results if r["verdict"] == "MISMATCH"]
    committed = json.loads(MANIFEST.read_text()) if MANIFEST.exists() else {}
    improved = []
    if a.check:
        for r in results:
            old = committed.get(r["id"])
            if not old or old["verdict"] == r["verdict"]:
                continue
            if VERDICT_RANK[r["verdict"]] < VERDICT_RANK[old["verdict"]]:
                fails.append(f"{r['id']}: verdict {old['verdict']} -> {r['verdict']}")
            else:
                improved.append(f"{r['id']}: {old['verdict']} -> {r['verdict']}")
    if not a.check:
        merged = {**committed, **{r["id"]: r for r in results}}
        MANIFEST.write_text(json.dumps(merged, indent=2) + "\n")

    for r in results:
        print(f"{r['verdict']:18} {r['id']}" + (f"  ({r['reason']})" if r.get("reason") else ""))
    print(
        f"media coverage: {COVERAGE['decoded']} files certified by decoded frames/audio, "
        f"{COVERAGE['bytes']} by bytes (logs, manifests, init segments, header-only outputs)"
    )
    print(f"\nbyte identity: {tally}")
    explained = [r for r in results if r["verdict"] == "mismatch_explained"]
    if explained:
        print("media lost to a named gap, one line each:")
        for r in explained:
            print(f"  {r['id']}: {', '.join(r['gaps'])}")
    for line in improved:
        print(f"BETTER  {line}  (rerun without --check to record it)")
    for f in fails:
        print(f"FAIL  {f}")
    if fails:
        print(f"\nbyte identity: RED ({len(fails)})")
        return 1
    print("byte identity: GREEN" + ("  (check)" if a.check else "  (written)"))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
