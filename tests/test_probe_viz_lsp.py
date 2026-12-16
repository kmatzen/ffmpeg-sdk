"""End-to-end tests for input-aware pre-flight, live Clip metadata, DAG visualization, and the .ff LSP."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import ffmpeg_sdk

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(scope="module")
def media_fixtures(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
    td = tmp_path_factory.mktemp("probe-viz-lsp")
    av = td / "av.mp4"
    silent = td / "silent.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc=size=320x180:rate=25:duration=2",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=48000:duration=2",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-y",
            str(av),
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
            "testsrc=size=320x180:rate=25:duration=2",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-an",
            "-y",
            str(silent),
        ],
        check=True,
    )
    return av, silent


def test_input_aware_preflight_catches_real_media_mismatches(
    media_fixtures: tuple[Path, Path], tmp_path: Path
) -> None:
    av, silent = media_fixtures

    ok_rep = ffmpeg_sdk.transcode(av, tmp_path / "ok.mp4").check(probe_inputs=True)
    assert ok_rep.ok and "in0" in ok_rep.probed_inputs
    assert ok_rep.probed_inputs["in0"].width == 320
    assert ok_rep.probed_inputs["in0"].audio_tracks == 1

    r_missing = ffmpeg_sdk.from_cli(
        f"ffmpeg -i {tmp_path / 'does_not_exist.mp4'} {tmp_path / 'o.mp4'}"
    ).check(probe_inputs=True, raise_on_error=False)
    assert not r_missing.ok and any("file not found" in e for e in r_missing.input_errors)

    r_track = ffmpeg_sdk.from_cli(
        f"ffmpeg -i {av} -map 0:v:0 -map 0:a:3 {tmp_path / 'o.mp4'}"
    ).check(probe_inputs=True, raise_on_error=False)
    assert not r_track.ok and any("track #3" in e for e in r_track.input_errors)

    r_silent = ffmpeg_sdk.from_cli(
        f"ffmpeg -i {silent} -map 0:v:0 -map 0:a:0 {tmp_path / 'o.mp4'}"
    ).check(probe_inputs=True, raise_on_error=False)
    assert not r_silent.ok and any("0 audio track(s)" in e for e in r_silent.input_errors)

    r_seek = ffmpeg_sdk.from_cli(f"ffmpeg -ss 00:01:00 -i {av} -c copy {tmp_path / 'o.mp4'}").check(
        probe_inputs=True, raise_on_error=False
    )
    assert not r_seek.ok and any("past input duration" in e for e in r_seek.input_errors)


def test_live_clip_metadata_in_ff_handles_av_and_silent_clips(
    media_fixtures: tuple[Path, Path], tmp_path: Path
) -> None:
    av, silent = media_fixtures
    script = """
    main = open($in)
    out_v = main.v
      |> scale(main.width / 2, main.height / 2)
      |> fade_out(0.5s, at: main.duration - 0.5s)
    out_c = if main.has_audio {
      clip(video: out_v, audio: main.a |> fade_out(0.5s, at: main.duration - 0.5s))
    } else {
      clip(video: out_v)
    }
    out_c -> $out { h264(crf: 26, preset: "ultrafast") }
    """
    out_av = tmp_path / "out_av.mp4"
    p_av = ffmpeg_sdk.from_dsl(script, params={"in": str(av), "out": str(out_av)})
    assert "st=1.5" in p_av.to_shell() and "afade" in p_av.to_shell()
    assert p_av.check(probe_inputs=True).ok
    assert p_av.run(probe_inputs=True).ok and out_av.exists()
    info_av = ffmpeg_sdk.probe_info(out_av)
    assert (info_av.width, info_av.height) == (160, 90) and info_av.has_audio

    out_sil = tmp_path / "out_sil.mp4"
    p_sil = ffmpeg_sdk.from_dsl(script, params={"in": str(silent), "out": str(out_sil)})
    assert "afade" not in p_sil.to_shell()
    assert p_sil.check(probe_inputs=True).ok
    assert p_sil.run(probe_inputs=True).ok and out_sil.exists()
    info_sil = ffmpeg_sdk.probe_info(out_sil)
    assert (info_sil.width, info_sil.height) == (160, 90) and not info_sil.has_audio

    with pytest.raises(ffmpeg_sdk.DSLTypeError) as exc:
        ffmpeg_sdk.from_dsl(
            'main = open($in)\nmain.a -> "o.mp4" {}',
            params={"in": str(silent)},
            source="silent.ff",
        )
    assert "no audio stream" in str(exc.value)


def test_visual_dag_inspector_formats_and_cli() -> None:
    pipe = ffmpeg_sdk.from_file(ROOT / "examples" / "pip_grid.ff")

    ascii_out = pipe.to_ascii()
    assert "Graph g0" in ascii_out
    assert "SPLIT" in ascii_out
    assert "xstack" in ascii_out
    assert "hd.mp4" in ascii_out and "preview.mp4" in ascii_out

    mermaid_out = pipe.to_mermaid()
    assert mermaid_out.startswith("flowchart LR")
    assert "subgraph g0" in mermaid_out
    assert ":::split" in mermaid_out

    dot_out = pipe.to_dot()
    assert "digraph ffmpeg_pipeline" in dot_out
    assert 'subgraph "cluster_g0"' in dot_out
    assert "shape=diamond" in dot_out

    env = {**os.environ, "PYTHONPATH": str(ROOT)}
    for fmt, marker in (("ascii", "Graph g0"), ("mermaid", "flowchart LR"), ("dot", "digraph")):
        res = subprocess.run(
            [
                sys.executable,
                "-m",
                "ffmpeg_sdk.cli",
                "graph",
                str(ROOT / "examples" / "pip_grid.ff"),
                "--format",
                fmt,
            ],
            capture_output=True,
            text=True,
            env=env,
            timeout=60,
            check=False,
        )
        assert res.returncode == 0, res.stderr
        assert marker in res.stdout


def test_cli_check_probe_inputs_flag(media_fixtures: tuple[Path, Path], tmp_path: Path) -> None:
    av, silent = media_fixtures
    env = {**os.environ, "PYTHONPATH": str(ROOT)}

    r_ok = subprocess.run(
        [
            sys.executable,
            "-m",
            "ffmpeg_sdk.cli",
            "check",
            "--probe-inputs",
            "--json",
            "--",
            "ffmpeg",
            "-i",
            str(av),
            "-c:v",
            "libx264",
            str(tmp_path / "o.mp4"),
        ],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
        check=False,
    )
    assert r_ok.returncode == 0
    payload = json.loads(r_ok.stdout)
    assert payload["ok"] is True and payload["probed_inputs"]["in0"]["width"] == 320

    r_bad = subprocess.run(
        [
            sys.executable,
            "-m",
            "ffmpeg_sdk.cli",
            "check",
            "--probe-inputs",
            "--json",
            "--",
            "ffmpeg",
            "-i",
            str(silent),
            "-map",
            "0:a:0",
            str(tmp_path / "o.mp4"),
        ],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
        check=False,
    )
    assert r_bad.returncode == 1
    assert json.loads(r_bad.stdout)["input_errors"]


def _lsp_frame(msg: dict) -> bytes:
    raw = json.dumps(msg).encode("utf-8")
    return f"Content-Length: {len(raw)}\r\n\r\n".encode("ascii") + raw


def _lsp_read_all(data: bytes) -> list[dict]:
    msgs, pos = [], 0
    while pos < len(data):
        sep = data.index(b"\r\n\r\n", pos)
        hdr = data[pos:sep].decode("ascii")
        n = int(
            next(
                line.split(":", 1)[1].strip()
                for line in hdr.splitlines()
                if line.lower().startswith("content-length")
            )
        )
        body = data[sep + 4 : sep + 4 + n]
        msgs.append(json.loads(body.decode("utf-8")))
        pos = sep + 4 + n
    return msgs


def test_ff_lsp_stdio_diagnostics_hover_and_completion() -> None:
    good_doc = (
        'main = open("in.mp4")\n'
        '(main.v |> scale(640x360) |> overlay(main.v, eof_action: "repeat")) -> "out.mp4" { h264 }\n'
    )
    bad_doc = 'main = open("in.mp4")\n(main.v |> hflipp) -> "out.mp4" { h264 }\n'
    attr_doc = 'main = open("in.mp4")\nmain.\n'

    stream = b"".join(
        [
            _lsp_frame({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}),
            _lsp_frame(
                {
                    "jsonrpc": "2.0",
                    "method": "textDocument/didOpen",
                    "params": {
                        "textDocument": {
                            "uri": "file:///test.ff",
                            "languageId": "ff",
                            "version": 1,
                            "text": good_doc,
                        }
                    },
                }
            ),
            _lsp_frame(
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "textDocument/hover",
                    "params": {
                        "textDocument": {"uri": "file:///test.ff"},
                        "position": {"line": 1, "character": 13},
                    },
                }
            ),
            _lsp_frame(
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "textDocument/completion",
                    "params": {
                        "textDocument": {"uri": "file:///test.ff"},
                        "position": {"line": 1, "character": 59},
                    },
                }
            ),
            _lsp_frame(
                {
                    "jsonrpc": "2.0",
                    "method": "textDocument/didChange",
                    "params": {
                        "textDocument": {"uri": "file:///test.ff", "version": 2},
                        "contentChanges": [{"text": bad_doc}],
                    },
                }
            ),
            _lsp_frame(
                {
                    "jsonrpc": "2.0",
                    "method": "textDocument/didChange",
                    "params": {
                        "textDocument": {"uri": "file:///test.ff", "version": 3},
                        "contentChanges": [{"text": attr_doc}],
                    },
                }
            ),
            _lsp_frame(
                {
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "textDocument/completion",
                    "params": {
                        "textDocument": {"uri": "file:///test.ff"},
                        "position": {"line": 1, "character": 5},
                    },
                }
            ),
            _lsp_frame({"jsonrpc": "2.0", "id": 5, "method": "shutdown", "params": {}}),
            _lsp_frame({"jsonrpc": "2.0", "method": "exit", "params": {}}),
        ]
    )

    env = {**os.environ, "PYTHONPATH": str(ROOT)}
    proc = subprocess.run(
        [sys.executable, "-m", "ffmpeg_sdk.cli", "lsp"],
        input=stream,
        capture_output=True,
        env=env,
        timeout=60,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")
    msgs = _lsp_read_all(proc.stdout)

    by_id = {m["id"]: m["result"] for m in msgs if "id" in m}
    diags = [
        m["params"]["diagnostics"]
        for m in msgs
        if m.get("method") == "textDocument/publishDiagnostics"
    ]

    assert by_id[1]["capabilities"]["hoverProvider"] is True
    assert "Filter `scale`" in by_id[2]["contents"]["value"]
    enum_labels = {it["label"] for it in by_id[3]["items"]}
    assert {"repeat", "endall", "pass"} <= enum_labels
    attr_labels = {it["label"] for it in by_id[4]["items"]}
    assert {"v", "a", "duration", "size", "has_audio"} <= attr_labels
    assert diags[0] == []
    assert len(diags[1]) == 1 and "hflip" in diags[1][0]["message"]
    assert diags[1][0]["range"]["start"]["line"] == 1
