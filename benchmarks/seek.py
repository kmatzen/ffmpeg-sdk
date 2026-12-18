"""Measure exact random access. Run from the repository with python -m benchmarks.seek."""

import argparse
import hashlib
import json
import platform
import random
import statistics
import subprocess
import tempfile
from pathlib import Path
from time import perf_counter

from ffmpeg_sdk import VideoReader


def measure(path, targets, expected, cache=None):
    samples = []
    landings = 0
    with VideoReader(path) as reader:
        if cache is not None:
            reader.build_index(cache_dir=cache)
        for n in targets:
            start = perf_counter()
            frame = reader[n]
            landings += reader.last_seek_indexed
            samples.append((perf_counter() - start) * 1000)
            actual = (frame.timestamp, hashlib.sha256(frame.to_bytes()).digest())
            if actual != expected[n]:
                raise AssertionError(f"Frame {n} differs from sequential decode")
    return {
        "verified_keyframe_seeks": landings,
        "median_ms": round(statistics.median(samples), 3),
        "total_ms": round(sum(samples), 3),
    }


def benchmark(directory, frames, gop, requests):
    path = directory / "long-gop.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=s=320x180:r=30",
            "-frames:v",
            str(frames),
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-g",
            str(gop),
            "-sc_threshold",
            "0",
            "-bf",
            "3",
            str(path),
        ],
        check=True,
    )
    targets = random.Random(42).sample(range(frames), requests)
    wanted = set(targets)
    with VideoReader(path) as reader:
        expected = {
            f.index: (f.timestamp, hashlib.sha256(f.to_bytes()).digest())
            for f in reader
            if f.index in wanted
        }
        start = perf_counter()
        index = reader.build_index(cache_dir=directory)
        build_ms = (perf_counter() - start) * 1000
    if len(index) != frames:
        raise AssertionError("Unexpected frame count")
    with VideoReader(path) as reader:
        start = perf_counter()
        cached = reader.build_index(cache_dir=directory)
        load_ms = (perf_counter() - start) * 1000
    if cached != index:
        raise AssertionError("Cached timestamp index changed")
    return {
        "platform": platform.system() + " " + platform.machine(),
        "ffmpeg": subprocess.check_output(["ffmpeg", "-version"], text=True).splitlines()[0],
        "frames": frames,
        "gop": gop,
        "requests": requests,
        "index_build_ms": round(build_ms, 3),
        "index_load_ms": round(load_ms, 3),
        "unindexed": measure(path, targets, expected),
        "indexed": measure(path, targets, expected, directory),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--frames", type=int, default=900)
    parser.add_argument("--gop", type=int, default=120)
    parser.add_argument("--requests", type=int, default=24)
    args = parser.parse_args()
    if args.gop < 1 or not 1 <= args.requests <= args.frames:
        parser.error("Require positive GOP and 1 <= requests <= frames")
    with tempfile.TemporaryDirectory() as tmp:
        print(json.dumps(benchmark(Path(tmp), args.frames, args.gop, args.requests), indent=2))
