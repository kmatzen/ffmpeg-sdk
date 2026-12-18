"""Compare synchronized RGB export latency on the same NVDEC frames."""

import argparse
import json
import math
import statistics
from time import perf_counter

from ffmpeg_sdk import VideoDevice, VideoReader


def summarize(samples):
    return {
        "median_ms": statistics.median(samples),
        "p95_ms": sorted(samples)[math.ceil(len(samples) * 0.95) - 1],
    }


def measure(cp, reader, ordinal, frames, warmup):
    stream = cp.cuda.get_current_stream()
    paths = ["dlpack", "cpu_round_trip"]
    samples = {name: [] for name in paths}
    for index in range(warmup + frames):
        frame = reader.read()
        if frame is None:
            raise ValueError(f"Need {warmup + frames} frames, found {index}")
        if frame.__dlpack_device__() != (2, ordinal):
            raise ValueError("Expected a CUDA frame on the selected device")
        # Alternate first access to balance any outstanding decode work.
        for name in paths:
            stream.synchronize()
            start = perf_counter()
            host = None
            if name == "dlpack":
                rgb = cp.from_dlpack(frame)
            else:
                host = frame.download().numpy("rgb24")
                rgb = cp.asarray(host)
            stream.synchronize()
            elapsed = (perf_counter() - start) * 1000
            if (
                rgb.shape != (frame.height, frame.width, 3)
                or rgb.dtype != cp.uint8
                or rgb.device.id != ordinal
            ):
                raise ValueError(f"Unexpected {name} output")
            if index >= warmup:
                samples[name].append(elapsed)
            del rgb, host
        paths.reverse()
    return {
        "frames": frames,
        "warmup": warmup,
        "width": frame.width,
        "height": frame.height,
        "format": frame.signal.format,
        **{name: summarize(values) for name, values in samples.items()},
    }


def benchmark(path, ordinal, frames, warmup):
    if frames <= 0 or warmup < 0 or ordinal < 0:
        raise ValueError("Expected positive frames and nonnegative warmup and device")
    import cupy as cp

    with (
        cp.cuda.Device(ordinal),
        VideoDevice("cuda", str(ordinal)) as device,
        VideoReader(path, device=device) as reader,
        cp.cuda.Stream(non_blocking=True),
    ):
        runtime = cp.cuda.runtime
        return {
            "device": ordinal,
            "gpu": runtime.getDeviceProperties(ordinal)["name"].decode(),
            "cupy": cp.__version__,
            "driver": runtime.driverGetVersion(),
            "runtime": runtime.runtimeGetVersion(),
            **measure(cp, reader, ordinal, frames, warmup),
        }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path")
    parser.add_argument("--device", type=int, default=0)
    parser.add_argument("--frames", type=int, default=100)
    parser.add_argument("--warmup", type=int, default=10)
    args = parser.parse_args()
    print(json.dumps(benchmark(args.path, args.device, args.frames, args.warmup), indent=2))
