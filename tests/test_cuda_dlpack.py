"""CPU conformance harness and an opt-in NVDEC/CuPy hardware test."""

import ctypes as ct
import gc
import os
import subprocess
import tempfile
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

import ffmpeg_sdk as ff
from ffmpeg_sdk import _cuda
from ffmpeg_sdk._video import CudaPlane, library

np = pytest.importorskip("numpy")


def host_kernel(source, name):
    """Run the actual pixel code as C++ with CPU-provided CUDA coordinates."""
    shim = """
    #include <math.h>
    #define __device__
    #define __global__
    struct Dim {unsigned x, y;};
    static Dim blockIdx, blockDim, threadIdx;
    extern "C" void position(unsigned x, unsigned y) { threadIdx = {x, y}; }
    """
    with tempfile.TemporaryDirectory() as directory:
        path = os.path.join(directory, "rgb.so")
        subprocess.run(
            ["c++", "-std=c++11", "-shared", "-fPIC", "-x", "c++", "-", "-o", path],
            input=shim + source,
            text=True,
            check=True,
        )
        lib = ct.CDLL(path)
    fn = getattr(lib, name)
    fn.argtypes = [ct.c_void_p] * 4 + [ct.c_int64] * 7 + [ct.c_float] * 7
    fn.restype = lib.position.restype = None

    def launch(grid, block, args):
        pointers = [a.ctypes.data for a in args[:4]]
        for row in range(grid[1] * block[1]):
            for col in range(grid[0] * block[0]):
                lib.position(col, row)
                fn(*pointers, *args[4:])

    return launch


host = SimpleNamespace(
    RawKernel=host_kernel, empty=np.empty, int64=np.int64, float32=np.float32, uint8=np.uint8
)


@pytest.mark.parametrize("fmt,shift", [("nv12", 0), ("p010le", 8), ("p016le", 8)])
def test_limited_range_and_odd_dimensions(fmt, shift):
    dtype = np.uint16 if shift else np.uint8
    y = np.array([[16, 235, 63]] * 3, dtype=dtype) << shift
    uv = np.array([[[128, 128], [102, 240]]] * 2, dtype=dtype) << shift
    rgb = _cuda._rgb(host, [y, uv], "bt709", "limited", fmt)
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
    planes = [y, np.full((1, 2, 2), mid, dtype=dtype)] if fmt == "p010le" else [y, c, c]
    rgb = _cuda._rgb(host, planes, "bt2020nc", "full", fmt)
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
    return simulate(monkeypatch)


def simulate(monkeypatch, fmt="nv12", samples=None):
    if samples is None:
        samples = [
            np.array([[16, 16, 235, 235]] * 2, dtype=np.uint8),
            np.full((1, 2, 2), 128, dtype=np.uint8),
        ]
    sources = {}
    info = []
    for plane in samples:
        rows = len(plane)
        data = plane.reshape(rows, -1)
        padded = np.pad(data, ((0, 0), (0, 4 // data.itemsize)), constant_values=7)
        sources[padded.ctypes.data] = padded
        info.append(
            CudaPlane(padded.ctypes.data, padded.strides[0], data.shape[1] * data.itemsize, rows)
        )
    driver = Driver(sources)

    class Output(np.ndarray):
        def __dlpack__(self, *, stream):
            driver.events.append(("export", stream))
            return np.asarray(self).__dlpack__()

    def activate(device):
        assert device == 2
        return nullcontext()

    cp = SimpleNamespace(
        cuda=SimpleNamespace(Device=activate, get_current_stream=lambda: driver),
        empty=lambda n, dtype: np.empty(n, dtype=dtype).view(
            Output if isinstance(n, tuple) else Allocation
        ),
        ndarray=lambda shape, dtype, memptr, strides: np.ndarray(
            shape, dtype, buffer=memptr.owner, strides=strides
        ),
        uint8=np.uint8,
        uint16=np.uint16,
        float32=np.float32,
        RawKernel=host_kernel,
        int64=np.int64,
        ascontiguousarray=np.ascontiguousarray,
    )
    monkeypatch.setattr(_cuda, "_cupy", lambda: cp)
    monkeypatch.setattr(_cuda, "_driver", lambda: driver)
    monkeypatch.setattr(_cuda, "_plane", lambda frame, i: info[i])
    frame = object.__new__(ff.Frame)
    frame.device = "cuda"
    frame.height, frame.width = samples[0].shape
    frame.signal = SimpleNamespace(format=fmt, rgb=False)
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


@pytest.mark.parametrize(
    "fmt,dtype,chroma",
    [
        ("nv12", np.uint8, [(2, 3, 2)]),
        ("p010le", np.uint16, [(2, 3, 2)]),
        ("p016le", np.uint16, [(2, 3, 2)]),
        ("yuv420p", np.uint8, [(2, 3)] * 2),
        ("yuv444p", np.uint8, [(3, 5)] * 2),
        ("yuv444p16le", np.uint16, [(3, 5)] * 2),
    ],
)
def test_native_batch(monkeypatch, fmt, dtype, chroma):
    samples = []
    for i, shape in enumerate([(3, 5), *chroma]):
        values = np.arange(np.prod(shape), dtype=dtype).reshape(shape) + 32 * i
        if dtype == np.uint16:
            values = (values + 512) << 6 if fmt == "p010le" else values + 32768
        samples.append(values)
    frame, driver, _ = simulate(monkeypatch, fmt, samples)
    planes = frame.cuda_planes()
    assert isinstance(planes, tuple) and len(planes) == len(samples)
    assert driver.events == READY + [f"copy{i}" for i in range(len(samples))] + ["fence"]
    for plane, expected in zip(planes, samples):
        assert plane.flags.c_contiguous and plane.dtype == expected.dtype
        np.testing.assert_array_equal(np.from_dlpack(plane), expected)
        plane.fill(0)
    for plane, expected in zip(frame.cuda_planes(), samples):
        np.testing.assert_array_equal(plane, expected)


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
    with pytest.raises(BufferError):
        frame.cuda_planes()
    info = CudaPlane(1, 2, 3, 4)
    assert library().frame_cuda_plane(frame._handle, 0, ct.byref(info)) < 0
    assert not info.address


@pytest.fixture
def red_clip(tmp_path):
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
    return path


@pytest.mark.skipif(os.getenv("FFIR_TEST_DECODER") != "cuda", reason="Requires CUDA and NVDEC")
def test_nvdec_hardware(red_clip):
    import cupy as cp

    path = red_clip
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
            y, uv = frame.cuda_planes()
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


@pytest.mark.skipif(
    os.getenv("FFIR_TEST_CUDA_TORCH") != "1", reason="Requires CUDA PyTorch and NVDEC"
)
def test_torch_stream_and_ownership(red_clip):
    import cupy as cp
    import torch

    ordinal = cp.cuda.runtime.getDevice()
    producer = cp.cuda.Stream(non_blocking=True)
    consumer = torch.cuda.Stream(device=ordinal)
    assert producer.ptr != consumer.cuda_stream

    with (
        ff.VideoDevice("cuda", str(ordinal)) as device,
        ff.VideoReader(red_clip, device=device) as reader,
        producer,
        torch.cuda.stream(consumer),
    ):
        frame = reader.read()
        rgb = torch.from_dlpack(frame)
        assert rgb.device == torch.device("cuda", ordinal)
        assert rgb.shape == (240, 320, 3) and rgb.dtype == torch.uint8
        # Queue reads on the PyTorch stream before any host synchronization.
        sample = rgb[0, 0].clone()
        rgb[0, 0].zero_()
        y, uv = (torch.from_dlpack(plane) for plane in frame.cuda_planes())
        luma = y[0, 0].clone()
        y[0, 0].zero_()
        fresh = torch.from_dlpack(frame)
        reader.seek_frame(0)
        assert reader.read().device == "cuda"
    del frame, reader, device
    gc.collect()
    consumer.synchronize()

    assert y.shape == (240, 320) and uv.shape == (120, 160, 2)
    assert y.device == uv.device == rgb.device
    assert y.dtype == uv.dtype == torch.uint8
    assert y[0, 0].item() == 0
    np.testing.assert_allclose(luma.cpu().numpy(), 81, atol=2)
    np.testing.assert_allclose(uv[0, 0].cpu().numpy(), [90, 240], atol=2)
    np.testing.assert_array_equal(rgb[0, 0].cpu().numpy(), [0, 0, 0])
    np.testing.assert_allclose(sample.cpu().numpy(), [255, 0, 0], atol=4)
    np.testing.assert_array_equal(fresh[0, 0].cpu().numpy(), sample.cpu().numpy())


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


def main10_reference(tmp_path):
    path = tmp_path / "main10.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=322x242:rate=25,format=yuv420p10le",
            "-frames:v",
            "3",
            "-c:v",
            "libx265",
            "-x265-params",
            "log-level=error:pools=none",
            "-pix_fmt",
            "yuv420p10le",
            str(path),
        ],
        check=True,
    )
    raw = subprocess.check_output(
        [
            "ffmpeg",
            "-v",
            "error",
            "-hwaccel",
            "none",
            "-i",
            str(path),
            "-frames:v",
            "1",
            "-pix_fmt",
            "p010le",
            "-f",
            "rawvideo",
            "-",
        ]
    )
    data = np.frombuffer(raw, dtype="<u2").reshape(-1, 322)
    # Include values that would be lost by conversion through eight bits.
    assert np.any(data & 0xC0)
    return path, data[:242], data[242:].reshape(121, 161, 2)


@pytest.mark.skipif(os.getenv("FFIR_TEST_CUDA_MAIN10") != "1", reason="Requires HEVC Main10 NVDEC")
def test_main10_native_dlpack(tmp_path):
    import cupy as cp

    path, expected_y, expected_uv = main10_reference(tmp_path)
    producer = cp.cuda.Stream(non_blocking=True)
    consumer = cp.cuda.Stream(non_blocking=True)
    with (
        ff.VideoDevice("cuda", str(cp.cuda.runtime.getDevice())) as device,
        ff.VideoReader(path, device=device) as reader,
    ):
        frame = reader.read()
        assert frame.signal.format == "p010le"
        with producer:
            y, uv = frame.cuda_planes()
        with consumer:
            # CuPy arrays export on the current stream. Establish the dependency
            # explicitly because the packing kernels ran on a different stream.
            consumer.wait_event(producer.record())
            imported = [cp.from_dlpack(p) for p in (y, uv)]
            copies = [p.copy() for p in imported]
    del y, uv, frame, reader, device
    gc.collect()
    consumer.synchronize()
    del imported
    for actual, expected in zip(copies, (expected_y, expected_uv)):
        assert actual.dtype == cp.uint16
        np.testing.assert_array_equal(actual.get(), expected)


@pytest.mark.parametrize("fmt", list(_cuda._LAYOUTS))
@pytest.mark.parametrize("levels", ["full", "limited"])
def test_pitched_rgb_kernel(fmt, levels):
    # Cross block boundaries in both axes and keep row padding in every view.
    rng = np.random.default_rng(42)
    count, unit, interleaved, factor = _cuda._LAYOUTS[fmt]
    dtype = np.uint8 if unit == 1 else np.uint16
    planes = []
    gpu_planes = []
    if os.getenv("FFIR_TEST_DECODER") == "cuda":
        import cupy as cp
    else:
        cp = None
    for i in range(count):
        h, w = (9, 35) if not i or factor == 1 else (5, 18)
        shape = (h, w + i + 3, 2) if i and interleaved else (h, w + i + 3)
        data = rng.integers(0, 1 << (8 * unit), size=shape, dtype=dtype)
        if fmt == "p010le":
            data &= 0xFFC0
        planes.append(data[:, :w])
        if cp is not None:
            gpu_planes.append(cp.asarray(data)[:, :w])
    for matrix, (kr, kb) in _cuda._WEIGHTS.items():
        y = planes[0]
        u, v = (planes[1][:, :, 0], planes[1][:, :, 1]) if interleaved else planes[1:]
        scale = 256 if unit == 2 else 1
        peak = 65472 if fmt == "p010le" else np.iinfo(dtype).max
        offset, span, chroma = (
            (16 * scale, 219 * scale, 224 * scale) if levels == "limited" else (0, peak, peak)
        )
        rows, cols = np.indices(y.shape)
        cb, cr = [
            (p[rows // factor, cols // factor].astype(float) - 128 * scale) / chroma for p in (u, v)
        ]
        luma = (y.astype(float) - offset) / span
        kg = 1 - kr - kb
        expected = np.stack(
            [
                luma + 2 * (1 - kr) * cr,
                luma - 2 * (kb * (1 - kb) * cb + kr * (1 - kr) * cr) / kg,
                luma + 2 * (1 - kb) * cb,
            ],
            axis=-1,
        )
        rgb = _cuda._rgb(host, planes, matrix, levels, fmt)
        expected = np.rint(expected.clip(0, 1) * 255)
        np.testing.assert_allclose(rgb, expected, atol=1)
        if cp is not None:
            gpu = _cuda._rgb(cp, gpu_planes, matrix, levels, fmt)
            np.testing.assert_allclose(gpu.get(), expected, atol=1)
