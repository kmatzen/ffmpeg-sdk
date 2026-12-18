"""Application graphs bind callbacks at execution, never during parsing."""

from fractions import Fraction
from pathlib import Path
from threading import Event

import pytest

import ffmpeg_sdk as ff

EXAMPLE = Path(__file__).resolve().parents[1] / "examples/application.ff"


def test_roundtrip_and_bindings():
    job = ff.from_file(EXAMPLE)
    restored = ff.from_json(job.to_json())
    assert ff.from_dsl(ff.to_dsl(restored)).to_ir() == job.to_ir()
    for render in (job.to_ascii, job.to_dot, job.to_mermaid):
        assert all(name in render() for name in ("camera", "encode", "grade", "monitor"))
    for method in (job.run, job.plan, job.to_argv, lambda: next(job.iter_frames())):
        with pytest.raises(ValueError, match="run_application"):
            method()
    calls = []
    bindings = {"camera": lambda: calls.append(1), "monitor": print, "encode": print}
    with pytest.raises(ValueError, match="grade"):
        job.run_application(bindings)
    with pytest.raises(TypeError, match="grade"):
        job.run_application(dict(bindings, grade=0))
    assert not calls


@pytest.mark.parametrize(
    "script",
    [
        'external_source("a")',
        'external_source("a") |> external_sink("a")',
        'external_source("bad-name") |> external_sink("b")',
        'external_sink("b")',
        'open("a.mkv") |> external_sink("b")',
        'x = open("a.mkv")\nexternal_source("a") |> external_sink("b")',
        'a = external_source("a")\na |> external_transform("b")\na |> external_sink("c")',
    ],
)
def test_invalid_application(script):
    with pytest.raises(ff.DSLTypeError):
        ff.from_dsl(script)


def test_invalid_ir():
    ir = ff.from_file(EXAMPLE).to_ir()
    for parent in ("missing", "encode", "grade"):
        ir["application"][1]["from"] = parent
        assert not ff.from_ir(ir).check(raise_on_error=False).ok
    ir["application"][1]["from"] = "camera"
    for fields in ({"inputs": []}, {"ir_version": "1.0.0"}, {"application": [None]}):
        with pytest.raises(ff.ValidationError):
            ff.from_ir({**ir, **fields}).check()


def test_video_reader_writer(tmp_path):
    src, dst = tmp_path / "in.mkv", tmp_path / "out.mkv"
    with ff.VideoWriter(src, width=32, height=24, fps=25) as writer:
        for value in (10, 40, 80):
            writer.write(bytes([value]) * (32 * 24 * 3))
    original = []
    with ff.VideoReader(src) as reader, ff.VideoWriter(dst, width=32, height=24, fps=25) as writer:
        result = ff.from_file(EXAMPLE).run_application(
            {
                "camera": lambda: reader,
                "grade": lambda sample: bytes(255 - b for b in sample.data.to_bytes()),
                "monitor": original.append,
                "encode": lambda sample: writer.write(sample.data),
            }
        )
    assert result == ff.ApplicationResult(3, 0, False)
    assert [s.timestamp for s in original] == [Fraction(i, 25) for i in range(3)]
    assert [s.data.to_bytes()[0] for s in original] == [10, 40, 80]
    with ff.VideoReader(dst) as reader:
        assert [f.to_bytes()[0] for f in reader] == [245, 215, 175]


def test_interleaved_backpressure_and_cancellation():
    job = ff.from_dsl("""
        v = external_source("read") |> external_transform("double")
        v |> external_sink("left")
        v |> external_sink("right")
    """)
    stop = Event()
    left, right, transformed, closed = [], [], [], []

    def source():
        try:
            for i in range(100):
                assert len(left) == len(right) == i
                yield ff.MediaSample(i, Fraction(5 + i, 50), "audio" if i % 2 else "video")
        finally:
            closed.append(True)

    def first(sample):
        left.append(sample)
        if len(left) == 5:
            stop.set()

    def double(sample):
        transformed.append(sample.timestamp)
        return sample.data * 2

    bindings = {"read": source, "double": double, "left": first, "right": right.append}
    assert job.run_application(bindings, cancel=stop) == ff.ApplicationResult(3, 2, True)
    assert left == right
    assert [s.timestamp for s in left] == [Fraction(5 + i, 50) for i in range(5)]
    assert [s.data for s in left] == [0, 1, 4, 3, 8]
    assert transformed == [s.timestamp for s in left[::2]]
    assert job.run_application(bindings, cancel=stop) == ff.ApplicationResult(0, 0, True)
    assert closed == [True]


def test_failure_closes_source_and_can_rebind():
    job = ff.from_file(EXAMPLE)
    closed = []

    def source():
        try:
            yield ff.MediaSample(b"data", None)
        finally:
            closed.append(True)

    def fail(_):
        raise RuntimeError("broken sink")

    seen = []
    bindings = {"camera": source, "grade": lambda s: s.data, "encode": fail, "monitor": seen.append}
    with pytest.raises(RuntimeError, match="broken sink"):
        job.run_application(bindings)
    assert closed == [True] and not seen
    job.run_application(dict(bindings, encode=seen.append))
    assert closed == [True, True] and len(seen) == 2
