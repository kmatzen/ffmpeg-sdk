"""CUDA-only DLPack bridge. No CUDA headers, SDK linkage or CPU pixel staging."""

from __future__ import annotations

import ctypes as ct
import sys
from functools import lru_cache
from typing import NamedTuple

from ._video import CudaPlane, check, library

# CUDA driver API constants. FFmpeg normally creates its own non-primary context.
_CONTEXT = 1
_DEVICE_ORDINAL = 9
_K_DL_CUDA = 2
_EVENT_DISABLE_TIMING = 2
_LEGACY_STREAM = 1


def _check(status, operation):
    if status:
        raise BufferError(f"{operation} failed with CUDA driver status {status}")


@lru_cache(maxsize=1)
def _driver():
    try:
        driver = ct.WinDLL("nvcuda.dll") if sys.platform == "win32" else ct.CDLL("libcuda.so.1")
    except OSError as exc:
        raise BufferError("CUDA DLPack requires an NVIDIA driver") from exc
    ptr, addr = ct.c_void_p, ct.c_size_t
    driver.cuPointerGetAttribute.argtypes = [ptr, ct.c_int, addr]
    driver.cuCtxPushCurrent_v2.argtypes = [ptr]
    driver.cuCtxPopCurrent_v2.argtypes = [ct.POINTER(ptr)]
    driver.cuEventCreate.argtypes = [ct.POINTER(ptr), ct.c_uint]
    driver.cuEventRecord.argtypes = [ptr, ptr]
    driver.cuEventDestroy_v2.argtypes = [ptr]
    driver.cuStreamWaitEvent.argtypes = [ptr, ptr, ct.c_uint]
    driver.cuMemcpyPeerAsync.argtypes = [addr, ptr, addr, ptr, ct.c_size_t, ptr]
    return driver


def _attribute(address, key, kind):
    value = kind()
    _check(_driver().cuPointerGetAttribute(ct.byref(value), key, address), "cuPointerGetAttribute")
    return value.value


def _plane(frame, index):
    info = CudaPlane()
    check(library().frame_cuda_plane(frame._handle, index, ct.byref(info)))
    return info


def device(frame):
    address = _plane(frame, 0).address
    return (_K_DL_CUDA, _attribute(address, _DEVICE_ORDINAL, ct.c_int))


def _cupy():
    try:
        import cupy
    except ImportError as exc:
        raise BufferError("Install CuPy matching your CUDA runtime for GPU DLPack export") from exc
    return cupy


# Plane count, storage bytes per sample, interleaved UV, chroma subsampling factor.
_LAYOUTS = {
    "nv12": (2, 1, True, 2),
    "p010le": (2, 2, True, 2),
    "p016le": (2, 2, True, 2),
    "yuv420p": (3, 1, False, 2),
    "yuv444p": (3, 1, False, 1),
    "yuv444p16le": (3, 2, False, 1),
}


def _layout(frame):
    fmt = frame.signal.format
    if fmt not in _LAYOUTS:
        raise BufferError(f"Unsupported CUDA layout {fmt!r}. Use download() for CPU conversion")
    return _LAYOUTS[fmt]


class _Transfer(NamedTuple):
    view: object
    dst: int
    dst_ctx: int
    src: int
    src_ctx: int
    extent: int


def _prepare_plane(cp, frame, index):
    count, unit, interleaved, factor = _layout(frame)
    if not isinstance(index, int) or not 0 <= index < count:
        raise IndexError(index)
    plane = _plane(frame, index)
    channels = 2 if index and interleaved else 1
    step = factor if index else 1
    w, h = (frame.width + step - 1) // step, (frame.height + step - 1) // step
    if (
        plane.rows != h
        or plane.row_bytes != w * channels * unit
        or plane.pitch < plane.row_bytes
        or plane.pitch % unit
    ):
        raise BufferError("Unexpected CUDA frame geometry")
    # Copy only through the last visible byte. Padding stays private to this
    # temporary allocation. A regular runtime memcpy cannot assume the source
    # is addressable from CuPy's primary context.
    extent = (h - 1) * plane.pitch + plane.row_bytes
    storage = cp.empty(extent // unit, dtype=cp.uint8 if unit == 1 else cp.uint16)
    dst = storage.data.ptr
    src_ctx = _attribute(plane.address, _CONTEXT, ct.c_void_p)
    dst_ctx = _attribute(dst, _CONTEXT, ct.c_void_p)
    if not src_ctx or not dst_ctx:
        raise BufferError("Expected CUDA device allocations with owning contexts")
    shape = (h, w, channels) if channels == 2 else (h, w)
    strides = (plane.pitch, channels * unit, unit)[: len(shape)]
    view = cp.ndarray(shape, dtype=storage.dtype, memptr=storage.data, strides=strides)
    return _Transfer(view, dst, dst_ctx, plane.address, src_ctx, extent)


def _wait_for_decode(driver, src_ctx, stream):
    # FFmpeg devices opened by the SDK use CUDA's legacy default stream.
    # Record there, then restore CuPy's context before submitting the wait.
    event = ct.c_void_p()
    popped = ct.c_void_p()
    _check(driver.cuCtxPushCurrent_v2(src_ctx), "cuCtxPushCurrent")
    try:
        try:
            _check(driver.cuEventCreate(ct.byref(event), _EVENT_DISABLE_TIMING), "cuEventCreate")
            _check(driver.cuEventRecord(event, _LEGACY_STREAM), "cuEventRecord")
        finally:
            _check(driver.cuCtxPopCurrent_v2(ct.byref(popped)), "cuCtxPopCurrent")
        _check(driver.cuStreamWaitEvent(stream, event, 0), "cuStreamWaitEvent")
    finally:
        # CUDA defers reclamation while a recorded event is still in flight.
        if event.value:
            _check(driver.cuEventDestroy_v2(event), "cuEventDestroy")


def _copy_planes(cp, frame, indices):
    stream = cp.cuda.get_current_stream()
    if stream.is_capturing():
        raise BufferError("CUDA graph capture cannot retain decoder surfaces")
    # Allocate and validate every destination before enqueueing any copies.
    transfers = [_prepare_plane(cp, frame, index) for index in indices]
    src_ctx = transfers[0].src_ctx
    if any(t.src_ctx != src_ctx or t.dst_ctx != transfers[0].dst_ctx for t in transfers):
        raise BufferError("Inconsistent CUDA plane contexts")
    driver = _driver()
    _wait_for_decode(driver, src_ctx, stream.ptr)
    try:
        for t in transfers:
            _check(
                driver.cuMemcpyPeerAsync(t.dst, t.dst_ctx, t.src, t.src_ctx, t.extent, stream.ptr),
                "cuMemcpyPeerAsync",
            )
    finally:
        # Keep frame and all destinations alive until DMA completes, even when
        # a later enqueue fails. No device-wide barrier or per-plane host wait.
        stream.synchronize()
    return [t.view for t in transfers]


def cuda_planes(frame, indices=None):
    if indices is None:
        indices = range(_layout(frame)[0])
    cp = _cupy()
    with cp.cuda.Device(device(frame)[1]):
        return tuple(cp.ascontiguousarray(p) for p in _copy_planes(cp, frame, indices))


# Kr and Kb for the matrix selected by Frame.color_provenance.
_WEIGHTS = {
    "bt601": (0.299, 0.114),
    "bt470bg": (0.299, 0.114),
    "smpte170m": (0.299, 0.114),
    "bt709": (0.2126, 0.0722),
    "bt2020nc": (0.2627, 0.0593),
    "fcc": (0.30, 0.11),
    "smpte240m": (0.212, 0.087),
}


# One thread per output pixel. Strides are in samples, including when U and
# V are offset views into a single interleaved allocation.
_RGB_KERNEL = r"""
__device__ unsigned char quantize(float value) {
    return (unsigned char)rintf(fminf(1.f, fmaxf(0.f, value)) * 255.f);
}

extern "C" __global__ void rgb24(
    const Sample *y, const Sample *u, const Sample *v, unsigned char *out,
    long long width, long long height, long long sy, long long su, long long sv,
    long long step, long long subsample, float black, float span, float center,
    float chroma, float kr, float kg, float kb)
{
    const long long col = blockIdx.x * blockDim.x + threadIdx.x;
    const long long row = blockIdx.y * blockDim.y + threadIdx.y;
    if (col >= width || row >= height) return;

    const long long cy = row / subsample;
    const long long cx = (col / subsample) * step;
    const float luma = (y[row * sy + col] - black) / span;
    const float cb = (u[cy * su + cx] - center) / chroma;
    const float cr = (v[cy * sv + cx] - center) / chroma;
    const float red = luma + (2.f - 2.f * kr) * cr;
    const float blue = luma + (2.f - 2.f * kb) * cb;
    const float green = (luma - kr * red - kb * blue) / kg;
    unsigned char *pixel = out + 3 * (row * width + col);
    pixel[0] = quantize(red);
    pixel[1] = quantize(green);
    pixel[2] = quantize(blue);
}
"""


@lru_cache(maxsize=2)
def _kernel(factory, unit):
    sample = {1: "unsigned char", 2: "unsigned short"}[unit]
    return factory(f"typedef {sample} Sample;\n" + _RGB_KERNEL, "rgb24")


def _rgb(cp, planes, matrix, levels, fmt):
    if matrix not in _WEIGHTS or levels not in ("full", "limited"):
        raise BufferError("Unsupported CUDA color interpretation")
    kr, kb = _WEIGHTS[matrix]
    y = planes[0]
    u, v = (planes[1][:, :, 0], planes[1][:, :, 1]) if len(planes) == 2 else planes[1:]
    h, w = y.shape
    unit = y.dtype.itemsize
    _, _, interleaved, factor = _LAYOUTS[fmt]
    # P010 stores 10 significant bits in the high bits of each 16-bit word.
    scale = 256 if unit == 2 else 1
    full_scale = 1023 * 64 if fmt == "p010le" else 256 * scale - 1
    black, span, chroma = (
        (16 * scale, 219 * scale, 224 * scale)
        if levels == "limited"
        else (0, full_scale, full_scale)
    )
    pitches = [p.strides[0] // unit for p in (y, u, v)]
    geometry = (w, h, *pitches, 2 if interleaved else 1, factor)
    color = (black, span, 128 * scale, chroma, kr, 1 - kr - kb, kb)
    out = cp.empty((h, w, 3), dtype=cp.uint8)
    args = (y, u, v, out, *map(cp.int64, geometry), *map(cp.float32, color))
    grid = ((w + 31) // 32, (h + 7) // 8)
    _kernel(cp.RawKernel, unit)(grid, (32, 8), args)
    return out


def export(frame, *, stream=None, max_version=None, dl_device=None, copy=None):
    if copy is False:
        raise BufferError("DLPack export requires an isolated copy")
    if stream is not None and (not isinstance(stream, int) or stream == 0 or stream < -1):
        raise BufferError("Invalid CUDA consumer stream")
    target = device(frame)
    if dl_device is not None and tuple(dl_device) != target:
        raise BufferError("CUDA DLPack export cannot change devices")
    count = _layout(frame)[0]
    cp = _cupy()
    with cp.cuda.Device(target[1]):
        planes = _copy_planes(cp, frame, range(count))
        color = frame.color_provenance
        rgb = _rgb(cp, planes, color["matrix"][0], color["range"][0], frame.signal.format)
        # Export the legacy capsule even when a newer maximum is accepted.
        # CuPy owns the allocation and hands off its producer stream to the consumer.
        return rgb.__dlpack__(stream=stream)
