"""Device conformance. CPU tests are unconditional. CI also exercises device storage."""

import gc
import os
import subprocess
import sys
from fractions import Fraction

import pytest

import ffmpeg_sdk as ff


def video(tmp_path, width=320):
    path = tmp_path / f"{width}.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"testsrc2=size={width}x240:rate=25",
            "-frames:v",
            "45",
            "-pix_fmt",
            "yuv420p",
            "-c:v",
            "libx264",
            "-g",
            "12",
            "-bf",
            "2",
            "-colorspace",
            "bt709",
            str(path),
        ],
        check=True,
    )
    return path


def test_device_selection(tmp_path):
    types = ff.device_types()
    assert len(set(types)) == len(types)
    assert "cpu" not in types
    path = video(tmp_path)
    with pytest.raises(ValueError, match="uncompiled"):
        ff.VideoReader(path, device="invalid")
    with ff.VideoReader(path, device="cpu") as reader:
        assert reader.device == "cpu"
        frame = reader.read()
    assert frame.device == "cpu"
    assert frame.download() is frame
    assert frame.__dlpack_device__() == (1, 0)
    with pytest.raises(BufferError):
        frame.__dlpack__(copy=False)


def device_backend():
    backend = os.getenv("FFIR_TEST_DEVICE")
    if backend:
        return backend
    if sys.platform == "darwin":
        return "videotoolbox"
    pytest.skip("Set FFIR_TEST_DEVICE=vulkan to exercise hardware frame storage")


def test_device_storage_and_lifetime(tmp_path):
    backend = device_backend()
    path = video(tmp_path)
    other = video(tmp_path, 352)
    with ff.VideoDevice(backend) as device:
        with ff.VideoReader(path, color=ff.color.BT709) as reader:
            source = reader[2]
            original = source.to_bytes()
            signal = source.signal
            retained = source.upload(device)
            assert retained.device == backend
            assert retained.signal == signal
            assert retained.color_provenance == source.color_provenance
            assert retained.timestamp == Fraction(2, 25)
            for _ in range(4):
                frame = reader.read()
                assert frame.upload(device).download().to_bytes() == frame.to_bytes()
            del source
        with ff.VideoReader(other) as reader:
            frame = reader.read()
            assert frame.upload(device).download().to_bytes() == frame.to_bytes()
        for access in (retained.to_bytes, retained.__dlpack_device__, retained.__dlpack__):
            with pytest.raises(BufferError, match="download"):
                access()
        with pytest.raises(BufferError):
            retained.upload(device)
    device.close()
    with pytest.raises(ValueError, match="closed"):
        ff.VideoReader(path, device=device)
    gc.collect()
    restored = retained.download()
    assert restored.device == "cpu"
    assert restored.signal == signal
    assert restored.index == 2 and restored.timestamp == Fraction(2, 25)
    assert restored.to_bytes() == original
    np = pytest.importorskip("numpy")
    pixels = np.from_dlpack(restored)
    del retained, restored
    gc.collect()
    assert pixels.tobytes() == original


def test_no_silent_fallback(tmp_path):
    backend = device_backend()
    path = tmp_path / "ffv1.mkv"
    with ff.VideoWriter(path, width=32, height=24, fps=25) as writer:
        writer.write(bytes(32 * 24 * 3))
    with ff.VideoDevice(backend) as device, pytest.raises(OSError):
        ff.VideoReader(path, device=device)


def test_device_decode_seek_and_close(tmp_path):
    backend = os.getenv("FFIR_TEST_DECODER")
    if not backend:
        if sys.platform != "darwin":
            pytest.skip("Set FFIR_TEST_DECODER to a backend with H.264 decoding")
        backend = "videotoolbox"
    path = video(tmp_path)
    with ff.VideoDevice(backend) as device:
        reader = ff.VideoReader(path, device=device)
    with reader:
        assert reader.device == backend
        first = reader.read()
        assert first.device == backend
        assert reader[3].device == backend
        assert reader[0].device == backend
        reader.build_index()
        later = reader[40]
        assert reader.last_seek_indexed
        assert later.device == backend
        assert later.timestamp == Fraction(40, 25)
        assert reader[0].device == backend
    assert first.download().to_bytes() != later.download().to_bytes()
