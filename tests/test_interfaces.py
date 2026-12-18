"""Run one GIF workflow through the Python graph, .ff, CLI and public C APIs."""

import hashlib
import json
import subprocess
from fractions import Fraction
from pathlib import Path

import pytest

import ffmpeg_sdk as ff

pytest.importorskip("numpy")
from examples import use_cases

ROOT = Path(__file__).resolve().parents[1]
GIF = ROOT / "examples/gif"


def decoded(directory):
    with ff.VideoReader(directory / "palette.png") as reader:
        assert (reader.width, reader.height) == (16, 16)
    path = directory / "preview.gif"
    (stream,) = ff.probe_media(path)["streams"]
    assert stream["codec_name"] == "gif"
    assert Fraction(stream["duration"]) == 3
    assert b"NETSCAPE2.0\x03\x01\x00\x00\x00" in path.read_bytes()
    digest = hashlib.sha256()
    with ff.VideoReader(path) as reader:
        assert (reader.width, reader.height) == (320, 180)
        timestamps = []
        for frame in reader:
            timestamps.append(frame.timestamp)
            digest.update(frame.to_bytes())
    assert timestamps == [Fraction(i, 10) for i in range(30)]
    return digest.hexdigest()


def test_gif_interfaces(tmp_path):
    src = tmp_path / "source clip.mkv"
    use_cases.demo(src)
    python, dsl, cli, native = [
        tmp_path / name for name in ("python", "dsl", "cli jobs", "native jobs")
    ]

    python.mkdir()
    use_cases.gif(src, python)
    expected = decoded(python)

    dsl.mkdir()
    params = {"in": str(src), "palette": str(dsl / "palette.png")}
    for stage in ("palette", "encode"):
        if stage == "encode":
            params["out"] = str(dsl / "preview.gif")
        job = ff.from_file(GIF / f"{stage}.ff", params=params)
        job.run(probe_inputs=True, overwrite=False, raise_on_error=True)
    assert decoded(dsl) == expected

    subprocess.run([GIF / "run.sh", src, cli], cwd=ROOT, check=True)
    for stage in ("palette", "encode"):
        receipt = json.loads((cli / f"{stage}-receipt.json").read_text())
        assert receipt["ok"] and receipt["exit_codes"] == [0]
    assert decoded(cli) == expected

    subprocess.run([ROOT / "examples/build_c.sh"], cwd=ROOT, check=True)
    subprocess.run([GIF / "run.sh", "--plan", src, native], cwd=ROOT, check=True)
    command = [ROOT / "build/gif_passes", native / "palette.json", native / "encode.json"]
    subprocess.run(command, check=True)
    assert decoded(native) == expected
    # Replaying the plan must stop at the existing palette.
    retry = subprocess.run(command, capture_output=True, check=False)
    assert retry.returncode and b"already exists" in retry.stderr

    extract = ROOT / "build/extract_frame"
    path = native / "preview.gif"
    with ff.VideoReader(path) as reader:
        assert (
            subprocess.check_output([extract, path, "15"])
            == b"P6\n320 180\n255\n" + reader[15].to_bytes()
        )
    assert subprocess.run([extract, path, "-1"], capture_output=True, check=False).returncode == 2
