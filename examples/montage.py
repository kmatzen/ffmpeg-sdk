"""Render the montage.ff example with local demo footage and a synthesized score."""

import argparse
import wave
from pathlib import Path

import numpy as np

import ffmpeg_sdk as ff

# Sky, horizon, sun/moon, and three layers of terrain, from dawn to night.
SCENES = [
    ("734982", "ffb777", "fff2bb", "c66065", "79375a", "321e49"),
    ("066f99", "86e5df", "fff7cf", "27a1ac", "136883", "123954"),
    ("0a123c", "a25798", "fff4db", "583d7b", "302865", "111538"),
]


def landscape(path, scene, fps):
    """Pan across layered ridges, then reflect the skyline in rippled water."""
    sky, horizon, sun, *ridges = (
        np.frombuffer(bytes.fromhex(code), dtype=np.uint8).astype(float) for code in SCENES[scene]
    )
    w, h = 480, 270
    y, x = np.ogrid[:h, :w]
    gradient = sky + (horizon - sky) * (y / 180).clip(0, 1)[..., None]
    background = np.broadcast_to(gradient, (h, w, 3)).copy()
    if scene == 2:
        rng = np.random.default_rng(8)
        background[rng.integers(0, 113, 130), rng.integers(0, w, 130)] = sun
    with ff.VideoWriter(path, width=w, height=h, fps=fps) as writer:
        for index in range(3 * fps):
            t = index / fps
            pixels = background.copy()
            cx, cy = (127, 330, 234)[scene], (117 - 14 * t, 66, 87 - 8 * t)[scene]
            pixels[(x - cx) ** 2 + (y - cy) ** 2 < (36, 24, 28)[scene] ** 2] = sun
            for layer, color in enumerate(ridges):
                u = x + (layer + 1) ** 2 * 7 * t + scene * 111 + layer * 66
                edge = (
                    125 + 24 * layer + 15 * np.sin(u / 45) + 8 * np.cos(u / 19) + 4 * np.sin(u / 8)
                )
                pixels[y > edge] = color
            row = y[187:] - 187
            ripple = 2 * np.sin(row * 1.3 + t * 4) + row * 0.08 * np.cos(row * 0.6 - t * 3)
            reflection = pixels[186 - row * 2, (x + ripple.astype(int)) % w]
            pixels[187:] = 0.73 * reflection + 0.27 * ridges[1]
            writer.write(pixels.astype(np.uint8))


def soundtrack(path):
    """Play a plucked arpeggio at 120 bpm with a bass change every three beats."""
    rate = 48000
    t = np.arange(5 * rate) / rate
    music = np.zeros_like(t)
    for beat, root in enumerate((146.83, 174.61, 130.81, 146.83)):
        start = beat * 1.5
        dt = np.maximum(0, t - start)
        music += 0.18 * np.sin(2 * np.pi * root * dt) * np.exp(-1.7 * dt)
        for i, ratio in enumerate((2, 3, 4, 5, 4, 3)):
            dt = np.maximum(0, t - start - i * 0.25)
            phase = 2 * np.pi * root * ratio * dt
            music += (np.sin(phase) + 0.18 * np.sin(2 * phase)) * np.exp(-7 * dt) * 0.28
    with wave.open(str(path), "wb") as track:
        track.setparams((1, 2, rate, 0, "NONE", "not compressed"))
        track.writeframes((music.clip(-1, 1) * 32767).astype("<i2").tobytes())


def render(out):
    out.mkdir(parents=True)
    paths = {key: out / f"{key}.mkv" for key in ("first", "second", "third")}
    for scene, (path, fps) in enumerate(zip(paths.values(), (24, 30, 20))):
        landscape(path, scene, fps)
    paths.update(music=out / "music.wav", out=out / "montage.mp4")
    soundtrack(paths["music"])
    job = ff.from_file(
        Path(__file__).with_suffix(".ff"),
        params={key: str(path.resolve()) for key, path in paths.items()},
    )
    job.run(probe_inputs=True, overwrite=False, raise_on_error=True)
    return paths["out"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("build/montage"))
    args = parser.parse_args()
    if args.output.exists():
        parser.error("Choose a new output directory")
    print(render(args.output))
