# Video sessions

Install with `pip install -e '.[frames]'`. Use a C11 compiler, pkg-config and
FFmpeg 7 or newer development libraries (avcodec, avformat, avutil, swscale).
The Python bridge compiles a local shared library on first use. It caches the
result by source, platform architecture, library versions and build flags.
NumPy is optional until you request pixels or write arrays.

## Read, process and write

```python
import ffmpeg_sdk as ff

with ff.VideoReader("input.mp4") as source:
    first = source[0]
    bgr = first.numpy()                 # uint8 HWC, read-only
    rgb16 = first.numpy("rgb48le")      # encoded values, no tone mapping
    source.seek_frame(0)
    with ff.VideoWriter("edited.mkv", width=source.width, height=source.height,
                        fps=source.fps or 25) as sink:
        sink.consume(source, lambda frame: 255 - frame.numpy())
```

These are single-threaded local file sessions. The reader selects the best
video stream. The writer emits one video stream at a constant rational rate
and assigns timestamps in write order. Supply the desired rate explicitly
for VFR input. Audio and input timing are not passed through. Use a pipeline
for synchronized audio, stream copy and multiplexing. The Python writer
refuses existing paths by default. Native callers must manage overwrite policy.
Always close writers explicitly to check drain and trailer errors.

A frame holds its own reference to native storage. The default array is a
read-only view of the packed conversion and may have row padding. Conversion
may allocate. Use `copy=True` for independent mutable pixels. Views survive
reader closure. `np.from_dlpack(frame)` exports CPU RGB24 through a private
copy because DLPack consumers can write. Use `frame.numpy("rgb24")` when a
read-only view suffices. Do not call one session concurrently.

## Seeking and timing

`read()` returns a frame or None at EOF. `reader[n]` positions and consumes
frame n. Slices yield a lazy sequence and move the same cursor. Backward
seeks reopen the file and count decoded frames from the start. This costs
linear time but handles B-frames and VFR. `build_index()` decodes separately
once, retaining timestamps only. Negative indices and slices build this index.
`seek_time(0.5, mode="nearest")` positions the next read relative to the first
frame. Ties select the earliest frame. Exact mode requires a matching timestamp.
Missing timestamps prevent time seeking. Frame timestamps are absolute rational
seconds in the stream time base. Use `fractions.Fraction` for exact values.

## Color and HDR

Packed formats are rgb24, bgr24, rgb48le and bgr48le. `frame.source_color`
records detected tags. Pass `color=ff.color.BT709` to the reader to override
their interpretation. For an unspecified matrix the converter defaults to
BT.709 at 720 lines and above, BT.601 below. Unknown transfer functions require
an override for linear conversion. Raw packed arrays retain the source transfer
function and primaries. A writer expects code values in the intended output
transfer and primaries. It does not automatically transform the gamut.

```python
with ff.VideoReader("bt2020-pq.mp4") as source:
    with ff.VideoWriter("hdr.mp4", width=source.width, height=source.height,
                        fps=source.fps, codec="libx265", format="rgb48le",
                        hdr10=ff.HDR10Metadata(peak=1000)) as writer:
        for frame in source:
            if frame.color.primaries != "bt2020":
                raise ValueError("Expected BT.2020 primaries")
            writer.write_linear(frame.to_linear())
```

Linear arrays are RGB float32 in source primaries, with 1.0 at 100 nits by
default. HLG assumes a 1000-nit display. `preview()` produces RGB8 sRGB with a
Reinhard luminance curve. HDR10 output requires libx265 and uses BT.2020/D65
mastering primaries, PQ and 10-bit 4:2:0. Set the mastering and content-light
values for your material. Default FFV1 stores 8-bit BGR0 or 16-bit planar GBR
for exact RGB round trips. This does not preserve the original compressed stream.

## Native consumers

Build with `cmake -S . -B build/native && cmake --build build/native` and test
with `ctest --test-dir build/native`. Add `-DBUILD_SHARED_LIBS=ON` for a shared
library. Link the ffir_video target using add_subdirectory. See
[c/test_video.cpp](../c/test_video.cpp) for padded input and retained output,
[c/ffir_video.h](../c/ffir_video.h) for C ownership and error conventions, and
[c/ffir_opencv.hpp](../c/ffir_opencv.hpp) for the optional OpenCV adapter.
