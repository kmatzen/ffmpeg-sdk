# Media recipes

Run the [Python examples](use_cases.py) from the repository root. The default
run creates three seconds of motion and audio, then processes the clip eight
ways. It downloads no media. The CUDA example runs only when selected.

Use Python 3.10+, FFmpeg and ffprobe, a C compiler, pkg-config and FFmpeg
development headers as described in the [installation guide](../README.md#install--quick-start).
The demo uses libx264, AAC, FFV1, PCM, GIF and PNG. Install the SDK's NumPy extra
with NumPy 1.23 or newer for DLPack.

```sh
python -m pip install -e '.[frames]'
python -m examples.use_cases --list
python -m examples.use_cases
```

Open `build/use-cases/storyboard.png` to see the original colors on the top
row and the inverted colors below. Compare the transition with the first
entry in `cuts-cpu.json`. It should point to frame 36 at 3/2 seconds.
`report.json` summarizes each selected recipe.

| Goal | Case | Output and SDK feature |
| --- | --- | --- |
| Inspect incoming media | `audit` | `audit.json` combines stream and container metadata with the first frame's bit depth, color interpretation and dynamic HDR flags. |
| Make a review copy | `proxy` | `proxy.mp4` is a 160-pixel-wide H.264 preview with optional AAC. The validated pipeline in `proxy.json` records the input and output paths. |
| Make a looping preview | `gif` | `palette.png` stores the global palette. A second graph uses it to encode `preview.gif` at 10 fps. |
| Prepare speech for transcription | `speech` | `speech.wav` contains mono 16 kHz signed 16-bit PCM. The example imports an FFmpeg command with `from_cli()` and validates it against the input. |
| Browse a long clip | `storyboard` | `storyboard.png` tiles eight frames selected by decoded frame number. `index/` holds a reusable presentation timestamp index. |
| Find potential edits | `cuts` | `cuts-cpu.json` lists zero-based frame numbers, presentation times in seconds and mean absolute RGB changes on a sparse grid. NumPy imports each frame with DLPack. |
| Cover a fixed lower third | `mask` | `masked.mkv` shows a Python pixel edit in a native pipeline. The worker retains video timing and encodes available audio to PCM. This fixed mask does no object tracking. |
| Check an RGB intermediate | `lossless` | `rgb.mkv` stores the decoded RGB24 frames in FFV1. A second decode must match the original RGB SHA-256. The video-only writer uses a constant rate, falling back to 24 fps if unavailable. |
| Run cut detection on NVIDIA hardware | `cuda` | `cuts-cuda.json` uses the same scoring function with NVDEC and CuPy. Only the per-frame score returns to the host. |

## Encode a GIF in two passes

```sh
python -m examples.use_cases --case gif --output build/gif-demo
python -m examples.use_cases --case gif --input clip.mp4 --output build/clip-gif
```

The [GIF recipe](use_cases.py) runs two independent SDK graphs. Both read
the same source at 10 fps and scale it to 320 pixels wide with Lanczos
resampling. Change the shared `prepare()` function to tune both passes.

1. `palettegen` analyzes all sampled frames and writes a 16×16 PNG with
   256 palette entries.
2. `paletteuse` combines the resampled video and that PNG with Sierra
   dithering. The output loops indefinitely and contains no audio.

Ten fps gives each frame an exact ten-centisecond GIF delay. The generated
three-second clip produces 30 frames. For a single graph that keeps the
palette in memory, see [palette_gif.ff](palette_gif.ff). The SDK's
`two_pass=True` option controls bitrate allocation for video encoders and
is unrelated to GIF palette generation.

## Use your own footage

Choose a new output directory for each run. Repeat `--case` to combine
recipes. The runner refuses an existing directory to protect prior work.

```sh
python -m examples.use_cases --input interview.mp4 --output build/interview \
  --case audit --case speech --case storyboard
```

Start with a short, constant-resolution SDR clip with one video stream and
at most one audio stream. Silent clips skip speech extraction. The two FFV1
outputs can be large. The lossless check covers decoded RGB bytes only.
Use the [HDR guide](../docs/video.md) for high-precision material.

## Compare CPU and GPU detection

Use an NVIDIA GPU with H.264 decoding, CUDA-enabled FFmpeg and matching
CuPy as described in the [CUDA guide](../docs/video.md#cuda-dlpack).

```sh
python -m examples.use_cases --case cuts --case cuda --output build/compare
```

Compare the candidate frame numbers in the two JSON files. Color conversion
can change scores slightly. Both recipes flag a mean change of at least 55
on an 8-bit scale. Flashes can trigger candidates and gradual fades may be
missed. Adjust the threshold and sampling interval in `detect_cuts()` for
your material.

Run `python -m pytest -q tests/test_use_cases.py` to check the CPU examples
against generated clips with and without audio.
