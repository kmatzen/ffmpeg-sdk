"""Exercise the documented recipes with real media, without network access."""

import json
import subprocess
import wave

import pytest

import ffmpeg_sdk as ff

np = pytest.importorskip("numpy")

from examples import use_cases


def streams(path):
    return [s["codec_type"] for s in ff.probe_media(path)["streams"]]


def audio(path):
    return subprocess.check_output(
        ["ffmpeg", "-v", "error", "-i", str(path), "-map", "0:a", "-f", "s16le", "-"]
    )


def test_demo(tmp_path):
    out = tmp_path / "review files"
    use_cases.main(["--output", str(out)])
    report = json.loads((out / "report.json").read_text())
    assert set(report) == {
        "audit",
        "proxy",
        "gif",
        "speech",
        "storyboard",
        "cuts",
        "mask",
        "lossless",
    }
    assert report["audit"]["streams"] == ["h264", "pcm_s16le"]
    audit = json.loads((out / "audit.json").read_text())
    assert audit["first_frame"]["bit_depth"] == 8
    assert streams(out / "proxy.mp4") == ["video", "audio"]
    with ff.VideoReader(out / "proxy.mp4") as reader:
        assert (reader.width, reader.height) == (160, 90)
        assert len(reader.build_index()) == 72
    with ff.VideoReader(out / "palette.png") as palette:
        assert (palette.width, palette.height) == (16, 16)
    gif = out / "preview.gif"
    assert streams(gif) == ["video"]
    # The Netscape extension uses a zero repeat count for infinite looping.
    assert b"NETSCAPE2.0\x03\x01\x00\x00\x00" in gif.read_bytes()
    with ff.VideoReader(gif) as animation:
        assert (animation.width, animation.height) == (320, 180)
        assert animation.fps == 10
        frames = list(animation)
        assert len(frames) == 30
        assert frames[0].to_bytes() != frames[-1].to_bytes()
    with wave.open(str(out / "speech.wav")) as track:
        assert track.getnchannels() == 1 and track.getframerate() == 16000
        assert track.getsampwidth() == 2 and track.getnframes() == 48000
    job = ff.from_json((out / "proxy.json").read_text())
    assert job.to_ir()["outputs"][0]["url"] == str(out / "proxy.mp4")
    with ff.VideoReader(out / "storyboard.png") as reader:
        sheet = reader.read().numpy()
        assert sheet.shape == (180, 640, 3)
        assert np.abs(sheet[:90].astype(float) - sheet[90:]).mean() > 100
    hits = json.loads((out / "cuts-cpu.json").read_text())
    assert [(hit["frame"], hit["pts"]) for hit in hits] == [(36, "3/2")]
    src = out / "source.mkv"
    masked = out / "masked.mkv"
    assert audio(src) == audio(masked)
    with ff.VideoReader(src) as original, ff.VideoReader(masked) as edited:
        assert original.build_index() == edited.build_index()
        pixels = edited[36].numpy()
        assert pixels[125:].max() < 10 and pixels[:110].max() > 200
    assert report["mask"]["frames"] == report["lossless"]["frames"] == 72
    assert streams(out / "rgb.mkv") == ["video"]
    with ff.VideoReader(src) as original, ff.VideoReader(out / "rgb.mkv") as restored:
        for a, b in zip(original, restored, strict=True):
            assert a.to_bytes() == b.to_bytes()


def test_silent_input_and_existing_directory(tmp_path):
    src = tmp_path / "silent.mkv"
    with ff.VideoWriter(src, width=64, height=48, fps=25) as writer:
        for value in (50, 120):
            writer.write(bytes([value]) * (64 * 48 * 3))
    out = tmp_path / "selected"
    args = [
        "--input",
        str(src),
        "--output",
        str(out),
        "--case",
        "proxy",
        "--case",
        "mask",
        "--case",
        "speech",
    ]
    use_cases.main(args)
    assert streams(out / "proxy.mp4") == streams(out / "masked.mkv") == ["video"]
    assert not (out / "source.mkv").exists()
    assert not (out / "speech.wav").exists()
    assert "skipped" in json.loads((out / "report.json").read_text())["speech"]
    before = (out / "report.json").read_bytes()
    with pytest.raises(SystemExit):
        use_cases.main(args)
    assert (out / "report.json").read_bytes() == before
