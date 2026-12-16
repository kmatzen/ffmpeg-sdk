"""Tests for the C11 `libffir` library, `ffir` CLI, and `backend='libav'` differential parity."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import ffmpeg_sdk

ROOT = Path(__file__).resolve().parent.parent


def test_c_backend_differential_gate_is_green() -> None:
    res = subprocess.run(
        [sys.executable, str(ROOT / "tools" / "check_c_backend.py")],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    assert res.returncode == 0, res.stdout + res.stderr
    assert "c backend: GREEN" in res.stdout


def test_cli_run_with_libav_backend(tmp_path: Path) -> None:
    clip = tmp_path / "in.mp4"
    out = tmp_path / "out.mkv"
    subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc=size=160x90:rate=25:duration=1",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=48000:duration=1",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-y",
            str(clip),
        ],
        check=True,
    )
    env = {**os.environ, "PYTHONPATH": str(ROOT)}
    res = subprocess.run(
        [
            sys.executable,
            "-m",
            "ffmpeg_sdk.cli",
            "run",
            "--backend",
            "libav",
            "--json",
            "-q",
            "--",
            "ffmpeg",
            "-i",
            str(clip),
            "-vf",
            "scale=128:72",
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-c:a",
            "aac",
            str(out),
        ],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
        check=False,
    )
    assert res.returncode == 0, res.stdout + res.stderr
    payload = json.loads(res.stdout)
    assert payload["ok"] is True and out.exists()
    info = ffmpeg_sdk.probe_media(out)
    v = next(s for s in info["streams"] if s["codec_type"] == "video")
    assert (v["width"], v["height"]) == (128, 72)


def test_libav_backend_refuses_escape_hatch(tmp_path: Path) -> None:
    ir = json.loads((ROOT / "ir" / "examples" / "escape-hatch.ir.json").read_text())
    pipe = ffmpeg_sdk.from_ir(ir)
    with pytest.raises(ffmpeg_sdk.RunError) as exc:
        pipe.run(backend="libav", check=False, raise_on_error=True)
    assert "EscapeHatchUnsupported" in str(exc.value)
