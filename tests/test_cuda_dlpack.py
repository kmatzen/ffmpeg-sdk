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
        self.status = 0

    def cuPointerGetAttribute(self, output, key, address):
        if key == 9:
            output._obj.value = 2
        else:
            output._obj.value = 42 if address in self.source else 99
        return 0

    def cuMemcpyPeer(self, dst, dst_ctx, src, src_ctx, extent):
        assert (dst_ctx, src_ctx) == (99, 42)
        assert extent == self.source[src].nbytes - 4
        self.events.append("copy")
        ct.memmove(dst, src, extent)
        return self.status

    def deviceSynchronize(self):
        self.events.append("fence")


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
        cuda=SimpleNamespace(Device=activate, runtime=driver),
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
    assert driver.events == ["copy", "fence", "copy", "fence", ("export", 12345)]
    assert frame.cuda_plane(1).shape == (1, 2, 2)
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
    driver.status = 1
    with pytest.raises(BufferError, match="cuMemcpyPeer"):
        frame.__dlpack__()
    assert driver.events == ["copy"]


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
