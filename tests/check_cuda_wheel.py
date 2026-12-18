"""Compile the installed SDK's RGB kernels offline on Linux with NVIDIA NVRTC."""

import ctypes as ct
from importlib.metadata import distribution

from ffmpeg_sdk import _cuda


def check(status):
    if status:
        raise RuntimeError(f"NVRTC returned status {status}")


def compile_kernel(source, name, arch):
    lib = ct.CDLL(
        str(
            distribution("nvidia-cuda-nvrtc-cu12").locate_file(
                "nvidia/cuda_nvrtc/lib/libnvrtc.so.12"
            )
        )
    )
    program = ct.c_void_p()
    check(lib.nvrtcCreateProgram(ct.byref(program), source.encode(), b"rgb.cu", 0, None, None))
    try:
        options = (ct.c_char_p * 1)(f"--gpu-architecture={arch}".encode())
        result = lib.nvrtcCompileProgram(program, len(options), options)
        size = ct.c_size_t()
        if result:
            check(lib.nvrtcGetProgramLogSize(program, ct.byref(size)))
            log = ct.create_string_buffer(size.value)
            check(lib.nvrtcGetProgramLog(program, log))
            raise RuntimeError(f"NVRTC failed for {arch} ({result})\n{log.value.decode()}")
        # Check the unmangled entry point that CuPy looks up at launch.
        check(lib.nvrtcGetPTXSize(program, ct.byref(size)))
        ptx = ct.create_string_buffer(size.value)
        check(lib.nvrtcGetPTX(program, ptx))
        if f".entry {name}(".encode() not in ptx.value:
            raise RuntimeError(f"Missing PTX entry point {name}")
        check(lib.nvrtcGetCUBINSize(program, ct.byref(size)))
        if not size.value:
            raise RuntimeError(f"No machine code for {arch}")
        print(f"{arch} {name} compiled to {size.value} bytes of machine code")
    finally:
        check(lib.nvrtcDestroyProgram(ct.byref(program)))


def verify(source, name):
    for arch in ("sm_75", "sm_89"):
        compile_kernel(source, name, arch)


if __name__ == "__main__":
    for unit in (1, 2):
        print(f"Checking {unit * 8}-bit storage")
        _cuda._kernel(verify, unit)
