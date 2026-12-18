"""Synchronous application nodes. Only names and edges belong in the IR."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from contextlib import ExitStack
from dataclasses import dataclass, replace
from fractions import Fraction
from threading import Event
from typing import Any, Literal, cast

from ffmpeg_sdk.video import Frame


@dataclass(frozen=True)
class MediaSample:
    """Borrowed payload and presentation time in seconds on the source clock."""

    data: Any
    timestamp: Fraction | None
    media: Literal["video", "audio"] = "video"
    width: int | None = None
    height: int | None = None

    def __post_init__(self):
        if self.media not in ("video", "audio"):
            raise ValueError("Expected audio or video")
        if self.timestamp is not None and not isinstance(self.timestamp, Fraction):
            raise TypeError("Expected a Fraction in seconds or None")


@dataclass(frozen=True)
class ApplicationResult:
    video: int
    audio: int
    cancelled: bool


Source = Callable[[], Iterable[Frame | MediaSample]]
Callback = Callable[[MediaSample], Any]
Bindings = Mapping[str, Source | Callback]


def _dispatch(nodes: list[dict], callbacks: Bindings, item: MediaSample) -> None:
    """Keep all branch references local to this sample."""
    values = {nodes[0]["name"]: item}
    for node in nodes[1:]:
        sample = values[node["from"]]
        name = node["name"]
        callback = cast(Callback, callbacks[name])
        if node["kind"] == "sink":
            callback(sample)
        elif sample.media == "audio":
            values[name] = sample
        else:
            data = callback(sample)
            if data is None or isinstance(data, MediaSample):
                raise TypeError(f"Transform {name!r} must return a video payload")
            values[name] = replace(sample, data=data)


def execute(nodes: list[dict], bindings: Bindings, cancel: Event | None) -> ApplicationResult:
    """Run a validated tree. Complete the entire fan-out before pulling again."""
    callbacks = dict(bindings)
    names = {node["name"] for node in nodes}
    if names != callbacks.keys():
        raise ValueError(f"Expected exactly these bindings: {sorted(names)}")
    for name, callback in callbacks.items():
        if not callable(callback):
            raise TypeError(f"Binding {name!r} must be callable")

    stop = cancel if cancel is not None else Event()
    if stop.is_set():
        return ApplicationResult(0, 0, True)
    root = nodes[0]["name"]
    counts = {"video": 0, "audio": 0}
    with ExitStack() as stack:
        factory = cast(Source, callbacks[root])
        source = iter(factory())
        if hasattr(source, "close"):
            stack.callback(source.close)
        while not stop.is_set():
            try:
                item = next(source)
            except StopIteration:
                break
            if stop.is_set():
                break
            if isinstance(item, Frame):
                item = MediaSample(item, item.timestamp, width=item.width, height=item.height)
            if not isinstance(item, MediaSample):
                raise TypeError("Application sources must yield Frame or MediaSample")
            _dispatch(nodes, callbacks, item)
            counts[item.media] += 1
            del item
    return ApplicationResult(counts["video"], counts["audio"], stop.is_set())
