"""Conformance tests for retained video frames and persistent sessions."""

import gc
import itertools
import subprocess
import sys
from fractions import Fraction

import pytest

import ffmpeg_sdk as ff

np = pytest.importorskip("numpy")


def clip(tmp_path, fmt="rgb24"):
    path = tmp_path / "pixels.mkv"
    dtype = np.uint8 if fmt.endswith("24") else np.uint16
    pixels = np.random.default_rng(0).integers(0, np.iinfo(dtype).max, (6, 48, 64, 3), dtype=dtype)
    with ff.VideoWriter(path, width=64, height=48, fps=25, format=fmt) as writer:
        for image in pixels:
            writer.write(image[:, ::-1])
    return path, pixels[:, :, ::-1]


@pytest.mark.parametrize("fmt", ["bgr24", "rgb48le"])
def test_lossless_retention_and_precision(tmp_path, fmt):
    path, expected = clip(tmp_path, fmt)
    with ff.VideoReader(path) as reader:
        assert reader.fps == 25
        first = reader.read()
        assert first.pts == 0 and first.timestamp == 0
        view = first.numpy(fmt)
        assert not view.flags.writeable
        for frame in reader:
            np.testing.assert_array_equal(frame.numpy(fmt), expected[frame.index])
        assert reader.read() is None
    del first, reader
    gc.collect()
    np.testing.assert_array_equal(view, expected[0])


def test_seek_index_and_transform(tmp_path):
    path, expected = clip(tmp_path)
    with ff.VideoReader(path) as reader:
        assert reader.build_index() == tuple(Fraction(i, 25) for i in range(6))
        assert reader.position == 0
        for index in [5, 0, 4, 2, -1]:
            np.testing.assert_array_equal(reader[index].numpy(), expected[index])
        reader.seek_time(0.04, mode="exact")
        assert reader.read().index == 1
        assert [f.index for f in reader[1:5:2]] == [1, 3]
        with pytest.raises(IndexError):
            reader[6]
        reader.seek_frame(0)
        dest = tmp_path / "inverted.mkv"
        with ff.VideoWriter(dest, width=64, height=48, fps=25) as writer:
            writer.consume(reader, lambda f: 255 - f.numpy())
    with ff.VideoReader(dest) as reader:
        for f in reader:
            np.testing.assert_array_equal(f.numpy(), 255 - expected[f.index])


def test_errors_and_close(tmp_path):
    path, _ = clip(tmp_path)
    with pytest.raises(FileExistsError):
        ff.VideoWriter(path, width=64, height=48, fps=25)
    with pytest.raises(OSError):
        ff.VideoReader(tmp_path / "absent.mp4")
    with ff.VideoReader(path) as reader:
        with pytest.raises(IndexError):
            reader[20]
        assert reader.read().index == 0
    reader.close()
    with pytest.raises(ValueError):
        reader.read()
    with ff.VideoWriter(tmp_path / "new.mkv", width=64, height=48, fps=25) as writer:
        for bad in [np.zeros((64, 48, 3), np.uint8), np.zeros((48, 64, 3), np.uint16)]:
            with pytest.raises(ValueError):
                writer.write(bad)
        writer.write(np.zeros((48, 64, 3), np.uint8))
    writer.close()
    with pytest.raises(ValueError):
        writer.write(bad)


def test_linear_light_and_dlpack(tmp_path):
    path, _ = clip(tmp_path)
    with ff.VideoReader(path, color=ff.color.SRGB) as reader:
        f = reader.read()
        assert f.to_linear().dtype == np.float32
        assert f.preview().shape == (48, 64, 3)
        np.testing.assert_array_equal(np.from_dlpack(f), f.numpy("rgb24"))
    for transfer in ["srgb", "pq", "bt709"]:
        x = np.array([0.0, 0.001, 0.1, 0.5, 1.0])
        encoded = ff.color._transfer(x, transfer, encode=True)
        np.testing.assert_allclose(ff.color._transfer(encoded, transfer), x, atol=1e-6)


def test_hdr10_tags_and_flush(tmp_path):
    if "libx265" not in subprocess.check_output(["ffmpeg", "-hide_banner", "-encoders"], text=True):
        pytest.skip("HEVC encoder unavailable")
    path = tmp_path / "hdr.mp4"
    with ff.VideoWriter(
        path,
        width=64,
        height=64,
        fps=Fraction(30000, 1001),
        codec="libx265",
        format="rgb48le",
        hdr10=ff.HDR10Metadata(),
    ) as writer:
        for value in (0.1, 1.0, 4.0):
            writer.write_linear(np.full((64, 64, 3), value, dtype=np.float32))
    with ff.VideoReader(path) as reader:
        frames = list(reader)
        assert len(frames) == 3
        assert frames[0].color == ff.color.BT2020_PQ
        assert frames[0].hdr_metadata == ff.HDR10Metadata()
        assert frames[0].format == "yuv420p10le"
        assert frames[-1].to_linear().mean() > 2
    probe = subprocess.check_output(
        ["ffprobe", "-v", "error", "-show_frames", str(path)], text=True
    )
    assert "Mastering display metadata" in probe
    assert "max_content=1000" in probe


def test_streaming_worker_can_be_closed_early(monkeypatch):
    from ffmpeg_sdk import pipeline

    # A worker that cannot exit until the consumer closes proves incremental delivery.
    script = (
        "import sys, time, struct; sys.stdout.buffer.write(struct.pack('<II',1,1)+b'abc');"
        "sys.stdout.flush(); time.sleep(30)"
    )
    original = subprocess.Popen
    workers = []

    def launch(cmd, **kwargs):
        workers.append(original([sys.executable, "-c", script], **kwargs))
        return workers[-1]

    monkeypatch.setattr(pipeline, "ensure_ffir", lambda: "unused")
    monkeypatch.setattr(pipeline.subprocess, "Popen", launch)
    frames = ff.Pipeline.from_ir({"inputs": []}).iter_frames()
    assert next(frames) == (1, 1, b"abc")
    assert workers[0].poll() is None
    frames.close()
    assert workers[0].poll() is not None


def test_indexed_vfr_b_frames_nonzero_origin(tmp_path):
    path = tmp_path / "vfr.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=s=96x64:r=25:d=3",
            "-vf",
            "setpts=PTS+floor(N/3)+50",
            "-fps_mode",
            "vfr",
            "-c:v",
            "libx264",
            "-g",
            "12",
            "-bf",
            "2",
            str(path),
        ],
        check=True,
    )
    with ff.VideoReader(path) as reader:
        times = reader.build_index()
        assert times[0] > 0
        assert len({b - a for a, b in itertools.pairwise(times)}) > 1
        expected = [frame.numpy(copy=True) for frame in reader]
        accelerated = []
        for i in [1, 60, 8, 0, 44, 17]:
            reader.seek_time(times[i] - times[0], mode="exact")
            accelerated.append(reader.last_seek_indexed)
            frame = reader.read()
            assert frame.timestamp == times[i]
            np.testing.assert_array_equal(frame.numpy(), expected[i])
            np.testing.assert_array_equal(reader.read().numpy(), expected[i + 1])
        assert any(accelerated)


def test_framewright_colors():
    import os
    from pathlib import Path

    assets = os.getenv("FRAMEWRIGHT_ASSETS")
    if not assets:
        pytest.skip("Set FRAMEWRIGHT_ASSETS to Framewright's test_assets directory")
    for name, bgr in {
        "red": (0, 0, 255),
        "green": (0, 255, 0),
        "blue": (255, 0, 0),
        "magenta": (255, 0, 255),
        "skin": (87, 119, 178),
    }.items():
        with ff.VideoReader(Path(assets) / f"{name}_bt709_lossless.mkv") as reader:
            frame = reader.read()
            assert frame.color.matrix == "bt709"
            assert frame.color.range == "limited"
            np.testing.assert_allclose(frame.numpy("bgr24")[0, 0], bgr, atol=5)
            np.testing.assert_allclose(frame.numpy("bgr48le")[0, 0] / 257, bgr, atol=6)


def test_disk_index_invalidation(tmp_path):
    path, _ = clip(tmp_path)
    cache = tmp_path / "cache"
    with ff.VideoReader(path) as reader:
        times = reader.build_index(cache_dir=cache)
        assert len(list(cache.iterdir())) == 1
        path.touch()
        with pytest.raises(OSError, match="Source changed"):
            reader.seek_frame(1)
    with ff.VideoReader(path) as reader:
        assert reader.build_index(cache_dir=cache) == times
    next(cache.iterdir()).write_text("truncated")
    with ff.VideoReader(path) as reader:
        assert reader.build_index(cache_dir=cache) == times


def test_lossless_h264_rgb(tmp_path):
    if "libx264rgb" not in subprocess.check_output(
        ["ffmpeg", "-hide_banner", "-encoders"], text=True
    ):
        pytest.skip("libx264rgb unavailable")
    path = tmp_path / "rgb.mp4"
    pixels = np.random.default_rng(77).integers(0, 256, size=(48, 64, 3), dtype=np.uint8)
    with ff.VideoWriter(path, width=64, height=48, fps=24, codec="libx264rgb") as writer:
        writer.write(pixels)
    with ff.VideoReader(path) as reader:
        np.testing.assert_array_equal(reader.read().numpy(), pixels)


def test_pipeline_transform(tmp_path):
    source, _ = clip(tmp_path)
    target = tmp_path / "filtered.mkv"
    unused = tmp_path / "unused.mp4"
    job = ff.transcode(source, unused, scale=(32, 24), audio_codec=None)
    with ff.VideoWriter(target, width=32, height=24, fps=25) as writer:

        def paint(rgb):
            rgb[:] = (22, 13, 202)
            return rgb

        assert job.process_frames(writer, paint, max_frames=3) == 3
    assert not unused.exists()
    with ff.VideoReader(target) as reader:
        frames = list(reader)
        assert len(frames) == 3
        np.testing.assert_array_equal(frames[0].numpy()[0, 0], [22, 13, 202])


def test_midstream_signal_and_worker_parity(tmp_path):
    # Raw Annex B lets one decoder encounter new sequence headers without a
    # container normalizing format, timestamps or tags. First change only
    # the matrix, then change sampling at the same size, then change size.
    source = tmp_path / "transitions.h264"
    sections = [
        ("96x64", "yuv420p", "bt709", "tv"),
        ("96x64", "yuv420p", "smpte170m", "tv"),
        ("96x64", "yuv422p", "smpte170m", "tv"),
        ("128x80", "yuv422p", "bt709", "pc"),
    ]
    with source.open("wb") as stream:
        for size, fmt, matrix, levels in sections:
            subprocess.run(
                [
                    "ffmpeg",
                    "-v",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    f"testsrc2=s={size}:r=5:d=1",
                    "-pix_fmt",
                    fmt,
                    "-c:v",
                    "libx264",
                    "-x264-params",
                    f"bframes=0:colorprim={matrix}:transfer={matrix}:colormatrix={matrix}",
                    "-colorspace",
                    matrix,
                    "-color_range",
                    levels,
                    "-f",
                    "h264",
                    "pipe:1",
                ],
                stdout=stream,
                check=True,
            )

    with ff.VideoReader(source) as reader:
        initial = reader.signal
        frames = list(reader)
        assert len(frames) == 20
        assert reader.signal == initial
        assert reader.build_index() == tuple(f.timestamp for f in frames)
        if frames[0].timestamp is None:
            with pytest.raises(ValueError, match="timestamps"):
                reader.seek_time(0)
        assert reader[1].to_bytes() == frames[1].to_bytes()
    # Retained frames must report their own metadata even after reader.close().
    for frame, (size, fmt, matrix, levels) in zip(frames[::5], sections):
        signal = frame.signal
        assert (frame.width, frame.height) == tuple(map(int, size.split("x")))
        assert signal.bit_depth == 8 and not signal.rgb
        assert signal.chroma_width_factor == 2
        assert signal.chroma_height_factor == (2 if fmt == "yuv420p" else 1)
        assert signal.matrix == signal.primaries == signal.transfer == matrix
        assert signal.range == levels
    assert frames[0].signal.chroma_location == "left"
    assert frames[0].to_bytes() != frames[5].to_bytes()
    pipeline = ff.transcode(source, tmp_path / "unused.mp4", pix_fmt=None, audio_codec=None)
    assert list(pipeline.iter_frames()) == [(f.width, f.height, f.to_bytes()) for f in frames]


def test_color_provenance_unknown_override_and_rgb(tmp_path):
    source = tmp_path / "untagged.mkv"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=red:s=64x48",
            "-frames:v",
            "1",
            "-c:v",
            "ffv1",
            source,
        ],
        check=True,
    )
    with ff.VideoReader(source) as reader:
        frame = reader.read()
        assert frame.signal.matrix_code == 2
        assert frame.color_provenance["matrix"] == ("bt601", "height")
        assert frame.color_provenance["transfer"] == ("unknown", "unresolved")
    with ff.VideoReader(source, color=ff.color.BT709) as reader:
        override = reader.read()
        assert frame.signal == override.signal
        assert override.color_provenance["matrix"] == ("bt709", "override")
        assert override.to_bytes() != frame.to_bytes()
    path, _ = clip(tmp_path, "rgb48le")
    with ff.VideoReader(path) as reader:
        rgb = reader.read()
        assert rgb.signal.bit_depth == 16
        assert rgb.signal.rgb and rgb.signal.chroma_width_factor == 0
        assert rgb.color_provenance["range"] == ("full", "pixel_format")


def test_timestamp_index_skips_pixel_retention(tmp_path, monkeypatch):
    path, _ = clip(tmp_path)
    with ff.VideoReader(path) as reader:

        def no_frames(*args):
            pytest.fail("An index scan should skip Frame allocation")

        monkeypatch.setattr(ff.VideoReader, "read", no_frames)
        assert reader.build_index() == tuple(Fraction(i, 25) for i in range(6))
        assert reader.position == 0
