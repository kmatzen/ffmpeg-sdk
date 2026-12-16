"""Smoke test the installed wheel without extras or the source tree."""

import importlib.util
import tempfile
from pathlib import Path

assert importlib.util.find_spec("numpy") is None

from ffmpeg_sdk import VideoReader, VideoWriter  # noqa: E402

with tempfile.TemporaryDirectory() as tmp:
    source = Path(tmp) / "rgb.mkv"
    target = Path(tmp) / "copy.mkv"
    # Exercise padded rows and embedded zero bytes.
    pixels = bytes((i % 251 for i in range(35 * 24 * 3)))
    with VideoWriter(source, width=35, height=24, fps=25) as writer:
        writer.write(pixels)
        writer.write(memoryview(bytearray(pixels)))
    with VideoReader(source) as reader, VideoWriter(target, width=35, height=24, fps=25) as writer:
        writer.consume(reader)
    with VideoReader(target) as reader:
        assert [frame.to_bytes() for frame in reader] == [pixels, pixels]
