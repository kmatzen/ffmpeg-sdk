"""Test-only Framewright-style facade. Only the SDK owns media operations.

This is a compatibility fixture for the upstream Python binding tests, not
a package installed by ffmpeg-sdk. It handles local, video-only sessions.
"""

import logging
from dataclasses import dataclass, replace
from enum import IntEnum

import ffmpeg_sdk as sdk

_log = logging.getLogger(__name__)


class LogLevel(IntEnum):
    Quiet = logging.CRITICAL + 1
    Error = logging.ERROR
    Warning = logging.WARNING
    Info = logging.INFO


def set_log_level(level):
    _log.setLevel(LogLevel(level).value)


def get_log_level():
    return LogLevel(_log.level)


set_log_level(LogLevel.Error)


@dataclass
class HDR10Metadata:
    red_x: float = 0.708
    red_y: float = 0.292
    green_x: float = 0.170
    green_y: float = 0.797
    blue_x: float = 0.131
    blue_y: float = 0.046
    white_x: float = 0.3127
    white_y: float = 0.3290
    max_luminance: float = 1000
    min_luminance: float = 0.0001
    max_cll: int = 1000
    max_fall: int = 400

    def spec(self):
        return sdk.HDR10Metadata(
            self.max_luminance,
            self.min_luminance,
            self.max_cll,
            self.max_fall,
            (
                self.red_x,
                self.red_y,
                self.green_x,
                self.green_y,
                self.blue_x,
                self.blue_y,
                self.white_x,
                self.white_y,
            ),
        )


class _Session:
    _session = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self):
        if self._session is not None:
            self._session.close()
            self._session = None


class VideoReader(_Session):
    def open(self, path, force_bt709=False, force_full_range=False, tone_map_hdr=False):
        self.close()
        try:
            self._session = sdk.VideoReader(path)
        except OSError as error:
            _log.error("Cannot open %s: %s", path, error)
            return False
        reader = self._session
        self.width, self.height = reader.width, reader.height
        self.fps = float(reader.fps or 0)
        self.pixel_format, self.codec = reader.pixel_format, reader.codec
        self.forcing_bt709 = force_bt709
        self.forcing_full_range = force_full_range
        self.color_space = reader.color.matrix
        self.color_range = {"full": "pc", "limited": "tv"}.get(reader.color.range, "unknown")
        self.color_primaries = reader.color.primaries
        self.color_transfer = reader.color.transfer
        self.tone_mapping_active = tone_map_hdr and self.color_transfer in ("pq", "hlg")
        self.has_hdr10_metadata = False
        self.hdr10_metadata = HDR10Metadata()
        return True

    def _next(self):
        frame = self._session.read()
        if frame is None:
            return None
        if self.forcing_bt709:
            frame.color = replace(frame.color, matrix="bt709")
        if self.forcing_full_range:
            frame.color = replace(frame.color, range="full")
        metadata = frame.hdr_metadata
        if metadata:
            self.has_hdr10_metadata = True
            self.hdr10_metadata = HDR10Metadata(
                *(metadata.xy or HDR10Metadata().spec().xy),
                metadata.peak,
                metadata.minimum,
                metadata.max_cll,
                metadata.max_fall,
            )
        return frame

    def read(self):
        frame = self._next()
        if frame is None:
            return None
        if self.tone_mapping_active:
            return frame.preview()[:, :, ::-1].copy()
        return frame.numpy("bgr24", copy=True)

    def read16(self):
        frame = self._next()
        return None if frame is None else frame.numpy("bgr48le", copy=True)

    def read_linear(self):
        frame = self._next()
        return None if frame is None else frame.to_linear()[:, :, ::-1].copy()

    def seek(self, index):
        try:
            self._session.seek_frame(index)
            return True
        except (IndexError, OSError):
            return False

    def __iter__(self):
        while (frame := self.read()) is not None:
            yield frame


class VideoWriter(_Session):
    def __init__(self):
        self.hdr10_metadata = HDR10Metadata()

    def open(
        self, path, codec, width, height, fps, full_range=False, lossless=False, is_10bit=False
    ):
        self.close()
        encoders = {
            "h264": "libx264rgb" if lossless else "libx264",
            "hevc": "libx265",
            "ffv1": "ffv1",
        }
        if codec not in encoders or (is_10bit and codec != "hevc"):
            raise ValueError("Unsupported codec or HDR profile")
        color = None
        if not is_10bit and encoders[codec] in ("libx264", "libx265"):
            color = replace(sdk.color.BT709, range="full" if full_range else "limited")
        try:
            self._session = sdk.VideoWriter(
                path,
                width=width,
                height=height,
                fps=fps,
                codec=encoders[codec],
                color=color,
                format="bgr48le" if is_10bit else "bgr24",
                hdr10=self.hdr10_metadata.spec() if is_10bit else None,
            )
        except OSError as error:
            _log.error("Cannot open %s: %s", path, error)
            return False
        return True

    @property
    def timestamp(self):
        return float(self._session.position / self._session.fps)

    def write(self, image):
        self._session.write(image)
        return True

    def write_linear(self, image):
        self._session.write_linear(image[:, :, ::-1])
        return True

    release = _Session.close
