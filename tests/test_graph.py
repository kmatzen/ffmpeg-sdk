"""Tests for composable DAG graphs (`ffmpeg_sdk.Graph`), topological compilation, and full-graph pre-flight."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

import ffmpeg_sdk


@pytest.fixture(scope="module")
def sample_clips(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path, Path]:
    """Generate two short A/V clips and a small PNG logo for graph tests."""
    td = tmp_path_factory.mktemp("graph-clips")
    a = td / "a.mp4"
    b = td / "b.mp4"
    logo = td / "logo.png"
    for path, freq, src in (
        (a, 440, "testsrc=size=320x180:rate=25:duration=2"),
        (b, 660, "testsrc2=size=320x180:rate=25:duration=2"),
    ):
        subprocess.run(
            [
                "ffmpeg",
                "-hide_banner",
                "-loglevel",
                "error",
                "-f",
                "lavfi",
                "-i",
                src,
                "-f",
                "lavfi",
                "-i",
                f"sine=frequency={freq}:sample_rate=48000:duration=2",
                "-c:v",
                "libx264",
                "-preset",
                "ultrafast",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                "-y",
                str(path),
            ],
            check=True,
        )
    subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=red:s=64x64:d=0.1",
            "-frames:v",
            "1",
            "-y",
            str(logo),
        ],
        check=True,
    )
    return a, b, logo


def test_deeply_nested_helpers_auto_split_and_multi_output(
    sample_clips: tuple[Path, Path, Path], tmp_path: Path
) -> None:
    a, b, _ = sample_clips

    def bordered_inset(
        stream: ffmpeg_sdk.Stream, width: int, *, border: int = 4, color: str = "white"
    ) -> ffmpeg_sdk.Stream:
        return stream.scale(width, -2).pad(
            f"iw+{border * 2}", f"ih+{border * 2}", border, border, color=color
        )

    def pip(bg: ffmpeg_sdk.Stream, fg: ffmpeg_sdk.Stream, *, width: int = 80) -> ffmpeg_sdk.Stream:
        return bg.overlay(bordered_inset(fg, width), x="W-w-8", y=8)

    def grid_2x2(
        g: ffmpeg_sdk.Graph, streams: list[ffmpeg_sdk.Stream], *, cell: tuple[int, int] = (160, 90)
    ) -> ffmpeg_sdk.Stream:
        return g.xstack([s.scale(cell[0], cell[1]) for s in streams], grid="2x2")

    g = ffmpeg_sdk.Graph(title="nested-pip-grid")
    va = g.input(a)
    vb = g.input(b)

    mosaic = grid_2x2(g, [va.video, vb.video, va.video.filter("hflip"), vb.video.filter("vflip")])
    master_v = pip(mosaic, va.video, width=80)
    master_a = g.amix([va.audio.volume(0.8), vb.audio.volume(0.5)], duration="shortest")

    out_hd = tmp_path / "hd.mp4"
    out_sd = tmp_path / "sd.mp4"
    g.output(out_hd, video=master_v, audio=master_a, preset="ultrafast")
    g.output(out_sd, video=master_v.scale(160, 90), audio=master_a, preset="ultrafast")

    pipe = g.to_pipeline()
    shell = pipe.to_shell()
    assert "split=outputs=2" in shell
    assert "asplit=outputs=2" in shell
    assert pipe.check().ok

    receipt = pipe.run()
    assert receipt.ok, f"nested graph failed: {receipt.report}"
    for path, want_size in ((out_hd, (320, 180)), (out_sd, (160, 90))):
        assert path.exists() and path.stat().st_size > 0
        info = ffmpeg_sdk.probe_media(path)
        v = next(s for s in info["streams"] if s["codec_type"] == "video")
        au = next(s for s in info["streams"] if s["codec_type"] == "audio")
        assert (v["width"], v["height"]) == want_size
        assert au["codec_name"] == "aac"


def test_palette_gif_auto_split_and_executes(
    sample_clips: tuple[Path, Path, Path], tmp_path: Path
) -> None:
    a, _, _ = sample_clips

    def palette_gif(g: ffmpeg_sdk.Graph, video: ffmpeg_sdk.Stream) -> ffmpeg_sdk.Stream:
        prep = video.fps(10).scale(160, -2, flags="lanczos")
        pal = prep.filter("palettegen")
        return g.apply("paletteuse", [prep, pal], output_media="video")

    g = ffmpeg_sdk.Graph()
    inp = g.input(a)
    gif = tmp_path / "out.gif"
    g.output(gif, video=palette_gif(g, inp.video), video_codec="gif", pix_fmt=None, crf=None)

    pipe = g.to_pipeline()
    assert "split=outputs=2" in pipe.to_shell()
    assert pipe.check().ok
    receipt = pipe.run()
    assert receipt.ok and gif.exists() and gif.stat().st_size > 0


def test_concat_trimmed_av_segments_and_convert_node(
    sample_clips: tuple[Path, Path, Path], tmp_path: Path
) -> None:
    a, b, _ = sample_clips
    g = ffmpeg_sdk.Graph()
    ia = g.input(a)
    ib = g.input(b)

    seg1 = (ia.video.trim(start=0, end=0.5).scale(160, 90), ia.audio.trim(start=0, end=0.5))
    seg2 = (
        ib.video.trim(start=0.5, end=1.0).filter("hflip").scale(160, 90),
        ib.audio.trim(start=0.5, end=1.0),
    )
    cv, ca = g.concat([seg1, seg2], video=True, audio=True)
    cv = cv.convert(pix_fmt="yuv420p")

    out = tmp_path / "concat.mp4"
    g.output(out, video=cv, audio=ca, preset="ultrafast")
    pipe = g.to_pipeline()
    assert pipe.check().ok
    receipt = pipe.run()
    assert receipt.ok and out.exists()
    dur = float(ffmpeg_sdk.probe_media(out)["format"]["duration"])
    assert 0.8 <= dur <= 1.3


def test_synthetic_source_raw_filter_and_passthrough_audio(
    sample_clips: tuple[Path, Path, Path], tmp_path: Path
) -> None:
    a, _, _ = sample_clips
    g = ffmpeg_sdk.Graph()
    inp = g.input(a)
    _dead_branch = inp.video.scale(999, 999)
    bg = g.source("color", color="black", size="320x180", rate=25, duration=1)
    fg = inp.video.trim(duration=1).scale(160, 90).raw_filter("eq=brightness=0.1")
    comp = bg.overlay(fg, x=80, y=45)

    out = tmp_path / "slate.mp4"
    g.output(out, video=comp, audio=inp.audio, audio_codec="copy", preset="ultrafast")
    pipe = g.to_pipeline()
    assert "999" not in pipe.to_shell()
    assert pipe.check().ok
    receipt = pipe.run()
    assert receipt.ok and out.exists()


def test_watermark_example_ir_compiles_and_executes(
    sample_clips: tuple[Path, Path, Path], tmp_path: Path
) -> None:
    a, _, logo = sample_clips
    root = Path(__file__).resolve().parent.parent
    wm = ffmpeg_sdk.from_json(root / "ir" / "examples" / "watermark-graph.ir.json")
    ir = wm.to_ir()
    ir["inputs"][0]["url"] = str(a)
    ir["inputs"][1]["url"] = str(logo)
    out = tmp_path / "watermarked.mp4"
    ir["outputs"][0]["url"] = str(out)
    pipe = ffmpeg_sdk.from_ir(ir)
    assert "-filter_complex" in pipe.to_argv()
    assert pipe.check().ok
    receipt = pipe.run()
    assert receipt.ok and out.exists() and out.stat().st_size > 0


def test_complex_graph_preflight_catches_errors_up_front(
    sample_clips: tuple[Path, Path, Path],
) -> None:
    a, _, _ = sample_clips

    g_mismatch = ffmpeg_sdk.Graph()
    i1 = g_mismatch.input(a)
    g_mismatch.output("bad.mp4", audio=g_mismatch.amix([i1.video, i1.video]))
    with pytest.raises(ffmpeg_sdk.ValidationError) as exc1:
        g_mismatch.check()
    assert "mismatch" in str(exc1.value).lower()

    g_typo = ffmpeg_sdk.Graph()
    i2 = g_typo.input(a)
    g_typo.output("bad.mp4", video=i2.video.scale(160, 90).filter("hflipp"))
    with pytest.raises(ffmpeg_sdk.ValidationError) as exc2:
        g_typo.check()
    assert "hflip" in str(exc2.value)

    g_enum = ffmpeg_sdk.Graph()
    i3 = g_enum.input(a)
    g_enum.output("bad.mp4", video=i3.video.overlay(i3.video.scale(80, 45), eof_action="repeatd"))
    with pytest.raises(ffmpeg_sdk.ValidationError) as exc3:
        g_enum.check()
    assert "repeatd" in str(exc3.value)

    bad_cli = ffmpeg_sdk.from_cli(
        "ffmpeg -i a.mp4 -i b.mp4 -filter_complex [0:a][1:a]overlay[v] -map [v] out.mp4"
    )
    with pytest.raises(ffmpeg_sdk.ValidationError) as exc4:
        bad_cli.check()
    assert "mismatch" in str(exc4.value).lower()
