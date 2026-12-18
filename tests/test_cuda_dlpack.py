"""CPU conformance harness and an opt-in NVDEC/CuPy hardware test."""

import ctypes as ct
import gc
import os
import subprocess
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

import ffmpeg_sdk as ff
from ffmpeg_sdk import _cuda
from ffmpeg_sdk._video import CudaPlane, library

np = pytest.importorskip("numpy")


@pytest.mark.parametrize("fmt,shift", [("nv12", 0), ("p010le", 8), ("p016le", 8)])
def test_limited_range_and_odd_dimensions(fmt, shift):
    dtype = np.uint16 if shift else np.uint8
    y = np.array([[16, 235, 63]] * 3, dtype=dtype) << shift
    uv = np.array([[[128, 128], [102, 240]]] * 2, dtype=dtype) << shift
    rgb = _cuda._rgb(np, [y, uv], "bt709", "limited", fmt)
    assert rgb.shape == (3, 3, 3) and rgb.dtype == np.uint8
    np.testing.assert_allclose(rgb[0], [[0, 0, 0], [255, 255, 255], [255, 0, 0]], atol=1)


@pytest.mark.parametrize(
    "fmt,white,mid",
    [("yuv444p", 255, 128), ("p010le", 1023 << 6, 32768), ("yuv444p16le", 65535, 32768)],
)
def test_full_range(fmt, white, mid):
    dtype = np.uint8 if mid == 128 else np.uint16
    half = (511 << 6) if fmt == "p010le" else white // 2
    y = np.array([[0, half, white]], dtype=dtype)
    c = np.full_like(y, mid)
    rgb = _cuda._rgb(np, [y, c, c], "bt2020nc", "full", fmt)
    np.testing.assert_array_equal(rgb[0, :, 0], [0, 127, 255])


class Allocation(np.ndarray):
    @property
    def data(self):
        return SimpleNamespace(ptr=self.ctypes.data, owner=self)


class Driver:
    """Stand in for device memory and track the copy and fence order."""

    def __init__(self, source):
        self.source = source
        self.events = []
        self.pending = []
        self.fail = None
        self.ptr = 9876

    def is_capturing(self):
        return self.fail == "capture"

    def record(self, name):
        self.events.append(name)
        return int(name == self.fail)

    def cuCtxPushCurrent_v2(self, ctx):
        assert ctx == 42
        return self.record("push")

    def cuCtxPopCurrent_v2(self, ctx):
        ctx._obj.value = 42
        return self.record("pop")

    def cuEventCreate(self, event, flags):
        assert flags == 2
        event._obj.value = 123
        return self.record("create")

    def cuEventRecord(self, event, stream):
        assert (event.value, stream) == (123, 1)
        return self.record("record")

    def cuStreamWaitEvent(self, stream, event, flags):
        assert (stream, event.value, flags) == (self.ptr, 123, 0)
        return self.record("wait")

    def cuEventDestroy_v2(self, event):
        assert event.value == 123
        return self.record("destroy")

    def cuPointerGetAttribute(self, output, key, address):
        if key == 9:
            output._obj.value = 2
        else:
            output._obj.value = 42 if address in self.source else 99
        return 0

    def cuMemcpyPeerAsync(self, dst, dst_ctx, src, src_ctx, extent, stream):
        assert stream == self.ptr
        assert (dst_ctx, src_ctx) == (99, 42)
        assert extent == self.source[src].nbytes - 4
        if self.record(f"copy{len(self.pending)}"):
            return 1
        self.pending.append((dst, src, extent))
        return 0

    def synchronize(self):
        for args in self.pending:
            ct.memmove(*args)
        self.pending.clear()
        self.events.append("fence")


READY = ["push", "create", "record", "pop", "wait", "destroy"]


@pytest.fixture
def simulated(monkeypatch):
    y = np.array([[16, 16, 235, 235] + [7] * 4] * 2, dtype=np.uint8)
    uv = np.array([[128] * 4 + [8] * 4], dtype=np.uint8)
    sources = {a.ctypes.data: a for a in (y, uv)}
    driver = Driver(sources)
    info = [CudaPlane(a.ctypes.data, 8, 4, len(a)) for a in sources.values()]

    class Output(np.ndarray):
        def __dlpack__(self, *, stream):
            driver.events.append(("export", stream))
            return np.asarray(self).__dlpack__()

    def activate(device):
        assert device == 2
        return nullcontext()

    cp = SimpleNamespace(
        cuda=SimpleNamespace(Device=activate, get_current_stream=lambda: driver),
        empty=lambda n, dtype: np.empty(n, dtype=dtype).view(Allocation),
        ndarray=lambda shape, dtype, memptr, strides: np.ndarray(
            shape, dtype, buffer=memptr.owner, strides=strides
        ),
        uint8=np.uint8,
        uint16=np.uint16,
        float32=np.float32,
        stack=lambda *args, **kw: np.stack(*args, **kw).view(Output),
        ascontiguousarray=np.ascontiguousarray,
        rint=np.rint,
    )
    monkeypatch.setattr(_cuda, "_cupy", lambda: cp)
    monkeypatch.setattr(_cuda, "_driver", lambda: driver)
    monkeypatch.setattr(_cuda, "_plane", lambda frame, i: info[i])
    frame = object.__new__(ff.Frame)
    frame.device = "cuda"
    frame.width, frame.height = 4, 2
    frame.signal = SimpleNamespace(format="nv12", rgb=False)
    frame.color = frame.source_color = ff.color.BT709
    return frame, driver, info


def test_pitch_stream_and_independent_storage(simulated):
    frame, driver, _ = simulated
    assert frame.__dlpack_device__() == (2, 2)
    capsule = frame.__dlpack__(stream=12345, max_version=(1, 0), dl_device=(2, 2), copy=True)
    assert driver.events == READY + ["copy0", "copy1", "fence", ("export", 12345)]
    driver.events.clear()
    assert frame.cuda_plane(1).shape == (1, 2, 2)
    assert driver.events == READY + ["copy0", "fence"]
    luma = frame.cuda_plane(0)
    assert luma.flags.c_contiguous
    luma[:] = 9
    assert frame.cuda_plane(0)[0, 0] == 16
    for source in driver.source.values():
        source[:] = 1

    # The mock returns a real CPU capsule so NumPy can consume it without a GPU.
    class Consumer:
        def __dlpack__(self, **kwargs):
            return capsule

    pixels = np.from_dlpack(Consumer())
    np.testing.assert_array_equal(pixels[0, :, 0], [0, 0, 255, 255])


def test_reject_unsafe_requests(simulated):
    frame, driver, planes = simulated
    for args in ({"copy": False}, {"dl_device": (1, 0)}, {"stream": 0}, {"stream": -2}):
        with pytest.raises(BufferError):
            frame.__dlpack__(**args)
    with pytest.raises(IndexError):
        frame.cuda_plane(2)
    planes[0].pitch = 3
    with pytest.raises(BufferError, match="geometry"):
        frame.cuda_plane(0)
    assert not driver.events
    planes[0].pitch = 8
    planes[1].pitch = 3
    with pytest.raises(BufferError, match="geometry"):
        frame.__dlpack__()
    assert not driver.events


@pytest.mark.parametrize(
    "failure,operation,events",
    [
        ("capture", "graph capture", []),
        ("record", "cuEventRecord", ["push", "create", "record", "pop", "destroy"]),
        ("wait", "cuStreamWaitEvent", READY),
        ("copy1", "cuMemcpyPeerAsync", READY + ["copy0", "copy1", "fence"]),
    ],
)
def test_cleanup_on_failure(simulated, failure, operation, events):
    frame, driver, _ = simulated
    driver.fail = failure
    with pytest.raises(BufferError, match=operation):
        frame.__dlpack__()
    assert driver.events == events
    assert not driver.pending


def test_native_guard_on_cpu(tmp_path):
    path = tmp_path / "cpu.mkv"
    with ff.VideoWriter(path, width=32, height=24, fps=25) as writer:
        writer.write(bytes(32 * 24 * 3))
    with ff.VideoReader(path) as reader:
        frame = reader.read()
    with pytest.raises(BufferError):
        frame.cuda_plane(0)
    info = CudaPlane(1, 2, 3, 4)
    assert library().frame_cuda_plane(frame._handle, 0, ct.byref(info)) < 0
    assert not info.address


@pytest.mark.skipif(os.getenv("FFIR_TEST_DECODER") != "cuda", reason="Requires CUDA and NVDEC")
def test_nvdec_hardware(tmp_path):
    import cupy as cp

    path = tmp_path / "red.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=red:s=320x240:r=25",
            "-frames:v",
            "6",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-colorspace",
            "smpte170m",
            str(path),
        ],
        check=True,
    )
    ordinal = cp.cuda.runtime.getDevice()
    stream = cp.cuda.Stream(non_blocking=True)
    producer = cp.cuda.Stream(non_blocking=True)

    class SeparateProducer:
        def __init__(self, source):
            self.source = source

        def __dlpack_device__(self):
            return self.source.__dlpack_device__()

        def __dlpack__(self, **kwargs):
            assert kwargs["stream"] == stream.ptr
            with producer:
                return self.source.__dlpack__(**kwargs)

    with (
        ff.VideoDevice("cuda", str(ordinal)) as device,
        ff.VideoReader(path, device=device) as reader,
    ):
        frame = reader.read()
        assert frame.__dlpack_device__() == (2, ordinal)
        with stream:
            pixels = cp.from_dlpack(frame)
            pixels[0, 0] = 0
            y = frame.cuda_plane(0)
            uv = frame.cuda_plane(1)
            independent = cp.from_dlpack(SeparateProducer(frame))
            # Enqueue a read on the consumer before any host synchronization.
            sample = independent[0, 0].copy()
        reader.seek_frame(0)
        assert reader.read().device == "cuda"
    del frame, reader, device
    gc.collect()
    stream.synchronize()
    assert pixels.shape == (240, 320, 3) and pixels.dtype == cp.uint8
    assert pixels.device.id == ordinal
    assert y.shape == (240, 320) and uv.shape == (120, 160, 2)
    np.testing.assert_array_equal(pixels[0, 0].get(), [0, 0, 0])
    np.testing.assert_allclose(sample.get(), [255, 0, 0], atol=4)
    np.testing.assert_allclose(independent[0, 0].get(), [255, 0, 0], atol=4)

    from benchmarks.cuda_dlpack import benchmark

    report = benchmark(path, ordinal, frames=4, warmup=2)
    assert report["frames"] == 4
    for name in ("dlpack", "cpu_round_trip"):
        assert 0 < report[name]["median_ms"] <= report[name]["p95_ms"]


def test_benchmark_order_and_timing(simulated, monkeypatch):
    from benchmarks import cuda_dlpack

    frame, driver, _ = simulated
    cp = _cuda._cupy()

    def convert(source):
        driver.events.append("gpu" if source is frame else "cpu")
        return SimpleNamespace(shape=(2, 4, 3), dtype=np.uint8, device=SimpleNamespace(id=2))

    cp.asarray = cp.from_dlpack = convert
    monkeypatch.setattr(ff.Frame, "download", lambda self: SimpleNamespace(numpy=lambda fmt: fmt))
    clock = iter([0, 9, 10, 19, 20, 21, 21, 23, 23, 27, 27, 30])
    monkeypatch.setattr(cuda_dlpack, "perf_counter", lambda: next(clock))
    reader = SimpleNamespace(read=lambda: frame)
    report = cuda_dlpack.measure(cp, reader, 2, frames=2, warmup=1)
    assert report["dlpack"] == {"median_ms": 3000, "p95_ms": 4000}
    assert report["cpu_round_trip"] == {"median_ms": 2000, "p95_ms": 3000}
    assert driver.events == [
        event
        for path in ("gpu", "cpu", "cpu", "gpu", "gpu", "cpu")
        for event in ("fence", path, "fence")
    ]
