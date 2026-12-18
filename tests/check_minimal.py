"""Smoke test the installed wheel without extras or the source tree."""

import importlib.util
import sys
import tempfile
from pathlib import Path

import ffmpeg_sdk
import reelwright
from ffmpeg_sdk import MediaSample, VideoReader, VideoWriter, device_types, from_dsl

assert reelwright.__version__ == ffmpeg_sdk.__version__
assert reelwright.__all__ == ffmpeg_sdk.__all__
for name in ffmpeg_sdk.__all__:
    assert getattr(reelwright, name) is getattr(ffmpeg_sdk, name), name
assert importlib.util.find_spec("numpy") is None
assert isinstance(device_types(), tuple)
assert "cupy" not in sys.modules
assert "ffmpeg_sdk._cuda" not in sys.modules

with tempfile.TemporaryDirectory() as tmp:
    source = Path(tmp) / "rgb.mkv"
    target = Path(tmp) / "copy.mkv"
    # Exercise padded rows and embedded zero bytes.
    pixels = bytes(i % 251 for i in range(35 * 24 * 3))
    with VideoWriter(source, width=35, height=24, fps=25) as writer:
        writer.write(pixels)
        writer.write(memoryview(bytearray(pixels)))
    with VideoReader(source) as reader, VideoWriter(target, width=35, height=24, fps=25) as writer:
        writer.consume(reader)
    with VideoReader(target) as reader:
        assert reader.device == "cpu"
        assert [frame.download().to_bytes() for frame in reader] == [pixels, pixels]

samples = []
job = from_dsl('external_source("read") |> external_sink("write")')
job.run_application({"read": lambda: [MediaSample(b"rgb", None)], "write": samples.append})
assert samples == [MediaSample(b"rgb", None)]
