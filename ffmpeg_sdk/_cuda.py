"""CUDA-only DLPack bridge. No CUDA headers, SDK linkage or CPU pixel staging."""

from __future__ import annotations

import ctypes as ct
import sys
from functools import lru_cache

from ._video import CudaPlane, check, library

# CUDA driver API constants. FFmpeg normally creates its own non-primary context.
_CONTEXT = 1
_DEVICE_ORDINAL = 9
_K_DL_CUDA = 2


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
    driver.cuMemcpyPeer.argtypes = [addr, ptr, addr, ptr, ct.c_size_t]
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


def _copy_plane(cp, frame, index):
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
    _check(_driver().cuMemcpyPeer(dst, dst_ctx, plane.address, src_ctx, extent), "cuMemcpyPeer")
    # cuMemcpyPeer orders against both contexts but may return before the
    # device copy finishes. Keep the decoder frame alive through completion.
    cp.cuda.runtime.deviceSynchronize()
    shape = (h, w, channels) if channels == 2 else (h, w)
    strides = (plane.pitch, channels * unit, unit)[: len(shape)]
    return cp.ndarray(shape, dtype=storage.dtype, memptr=storage.data, strides=strides)


def cuda_plane(frame, index):
    cp = _cupy()
    with cp.cuda.Device(device(frame)[1]):
        return cp.ascontiguousarray(_copy_plane(cp, frame, index))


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


def _rgb(xp, planes, matrix, levels, fmt):
    if matrix not in _WEIGHTS or levels not in ("full", "limited"):
        raise BufferError("Unsupported CUDA color interpretation")
    kr, kb = _WEIGHTS[matrix]
    kg = 1 - kr - kb
    y = planes[0]
    u, v = (planes[1][:, :, 0], planes[1][:, :, 1]) if len(planes) == 2 else planes[1:]
    # P010 stores 10 significant bits in the high bits of each 16-bit word.
    scale = 256 if y.dtype.itemsize == 2 else 1
    full_scale = 1023 * 64 if fmt == "p010le" else 256 * scale - 1
    black, span, chroma = (
        (16 * scale, 219 * scale, 224 * scale)
        if levels == "limited"
        else (0, full_scale, full_scale)
    )

    def expand(channel):
        if channel.shape != y.shape:
            channel = channel.repeat(2, axis=0).repeat(2, axis=1)[: y.shape[0], : y.shape[1]]
        return (channel.astype(xp.float32) - 128 * scale) / chroma

    cb, cr = expand(u), expand(v)
    luma = (y.astype(xp.float32) - black) / span
    red = luma + (2 - 2 * kr) * cr
    blue = luma + (2 - 2 * kb) * cb
    green = (luma - kr * red - kb * blue) / kg
    rgb = xp.stack((red, green, blue), axis=2)
    return xp.rint(rgb.clip(0, 1) * 255).astype(xp.uint8)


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
        planes = [_copy_plane(cp, frame, i) for i in range(count)]
        color = frame.color_provenance
        rgb = _rgb(cp, planes, color["matrix"][0], color["range"][0], frame.signal.format)
        # Export the legacy capsule even when a newer maximum is accepted.
        # CuPy owns the allocation and hands off its producer stream to the consumer.
        return rgb.__dlpack__(stream=stream)
