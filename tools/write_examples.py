#!/usr/bin/env python3
"""Write ir/examples/*.ir.json and ir/examples/invalid/*.ir.json.

The examples are the IR's executable documentation: each one is what a verb
emits, and each negative is a mistake a person actually makes, kept so the
schema keeps refusing it.
"""

from __future__ import annotations

import json
from pathlib import Path

GOOD = Path(__file__).resolve().parent.parent / "ir" / "examples"
BAD = GOOD / "invalid"
GEN = {"name": "ffmpeg-sdk", "version": "0.0-spec", "source": "hand-written example"}
TARGET = {
    "ffmpeg_version": "9.0.2",
    "config_hash": "sha256:d5c46877044dc47c",
    "census_fingerprint": "sha256:1a2b3c4d5e6f7081",
    "license_class": "GPL",
}

GOOD_DOCS: dict[str, dict] = {}
BAD_DOCS: dict[str, dict] = {}


def good(name: str, doc: dict) -> None:
    doc.setdefault("ir_version", "1.0.0")
    doc.setdefault("generator", GEN)
    doc.setdefault("target", TARGET)
    GOOD_DOCS[name] = doc


def bad(name: str, doc: dict) -> None:
    doc.setdefault("ir_version", "1.0.0")
    BAD_DOCS[name] = doc


good(
    "transcode.ir.json",
    {
        "title": "mp4 -> h264/aac, the command everyone writes first",
        "global": {"threads": 0, "log_level": "warning"},
        "inputs": [{"id": "in0", "url": "in.mp4"}],
        "outputs": [
            {
                "id": "out0",
                "url": "out.mp4",
                "on_exists": "fail",
                "streams": [
                    {
                        "source": {"select": {"kind": "media", "file": "in0", "media": "video"}},
                        "codec": "libx264",
                        "rc": {"mode": "crf", "crf": 23},
                        "pix_fmt": "yuv420p",
                        "options": {"preset": "slow", "profile": "high", "level": "4.0"},
                    },
                    {
                        "source": {"select": {"kind": "media", "file": "in0", "media": "audio"}},
                        "codec": "aac",
                        "rc": {"mode": "abr", "bitrate": "192k"},
                        "language": "eng",
                        "disposition": {"default": True},
                    },
                ],
                "metadata": [{"key": "title", "value": "transcoded"}],
            }
        ],
        "progress": {
            "enabled": True,
            "fields": ["frame", "out_time", "speed", "progress"],
            "receipt": {"path": "out.mp4.receipt.json"},
        },
    },
)

good(
    "clip-exact-seek.ir.json",
    {
        "title": "exact 4s clip from 00:01:12.5, fast start, no keyframe wobble",
        "inputs": [
            {
                "id": "in0",
                "url": "in.mp4",
                "seek": {"at": "00:01:12.500", "duration": "4s", "mode": "exact"},
            }
        ],
        "outputs": [
            {
                "id": "out0",
                "url": "clip.mp4",
                "streams": [
                    {
                        "source": {
                            "select": {"kind": "media", "file": "in0", "media": "video", "index": 0}
                        },
                        "codec": "libx264",
                        "rc": {"mode": "crf", "crf": 20},
                        "pix_fmt": "yuv420p",
                        "force_key_frames": {"at": ["0"]},
                    },
                    {
                        "source": {
                            "select": {"kind": "media", "file": "in0", "media": "audio", "index": 0}
                        },
                        "codec": "aac",
                        "rc": {"mode": "abr", "bitrate": "160k"},
                    },
                ],
            }
        ],
    },
)

good(
    "watermark-graph.ir.json",
    {
        "title": "logo overlay: two inputs, one graph, typed pads",
        "inputs": [
            {"id": "in0", "url": "in.mp4"},
            {"id": "in1", "url": "logo.png", "format": "image2"},
        ],
        "graphs": [
            {
                "id": "g0",
                "nodes": [
                    {
                        "kind": "decode",
                        "id": "d0",
                        "input": "in0",
                        "select": {"kind": "media", "file": "in0", "media": "video", "index": 0},
                    },
                    {
                        "kind": "decode",
                        "id": "d1",
                        "input": "in1",
                        "select": {"kind": "media", "file": "in1", "media": "video", "index": 0},
                    },
                    {
                        "kind": "filter",
                        "id": "n0",
                        "filter": "scale",
                        "options": {"w": "320", "h": "-2", "flags": "lanczos"},
                    },
                    {
                        "kind": "convert",
                        "id": "c0",
                        "media": "video",
                        "pix_fmt": "yuv420p",
                        "color_space": "bt709",
                        "color_range": "tv",
                        "algorithm": "lanczos",
                    },
                    {
                        "kind": "filter",
                        "id": "n1",
                        "filter": "overlay",
                        "options": {"x": "W-w-24", "y": "24", "format": "auto"},
                        "input_pads": 2,
                    },
                    {"kind": "label", "id": "l0", "media": "video", "as": "vout"},
                ],
                "links": [
                    {
                        "from": {"node": "d0", "pad": 0, "media": "video"},
                        "to": {"node": "n1", "pad": 0, "media": "video"},
                    },
                    {
                        "from": {"node": "d1", "pad": 0, "media": "video"},
                        "to": {"node": "n0", "pad": 0, "media": "video"},
                    },
                    {
                        "from": {"node": "n0", "pad": 0, "media": "video"},
                        "to": {"node": "n1", "pad": 1, "media": "video"},
                    },
                    {
                        "from": {"node": "n1", "pad": 0, "media": "video"},
                        "to": {"node": "l0", "pad": 0, "media": "video"},
                    },
                ],
                "resources": {"filter_threads": 0},
            }
        ],
        "outputs": [
            {
                "id": "out0",
                "url": "out.mp4",
                "streams": [
                    {
                        "source": {"graph": "g0", "pad": "vout"},
                        "codec": "libx264",
                        "rc": {"mode": "crf", "crf": 21},
                        "pix_fmt": "yuv420p",
                    },
                    {
                        "source": {"select": {"kind": "media", "file": "in0", "media": "audio"}},
                        "codec": "copy",
                    },
                ],
                "map_metadata": [{"from": "in0", "kind": "global"}],
            }
        ],
    },
)

good(
    "loudnorm-two-pass.ir.json",
    {
        "title": "EBU R128 normalize: the two-pass loudnorm the manual calls a 3-step job",
        "inputs": [{"id": "in0", "url": "in.wav"}],
        "graphs": [
            {
                "id": "g0",
                "nodes": [
                    {
                        "kind": "decode",
                        "id": "d0",
                        "input": "in0",
                        "select": {"kind": "media", "file": "in0", "media": "audio", "index": 0},
                    },
                    {
                        "kind": "filter",
                        "id": "n0",
                        "filter": "loudnorm",
                        "options": {
                            "I": -16,
                            "TP": -1.5,
                            "LRA": 11,
                            "print_format": "json",
                            "linear": True,
                            "measured_I": -23.4,
                            "measured_TP": -1.9,
                            "measured_LRA": 9.8,
                            "measured_thresh": -26.1,
                            "offset": 1.2,
                        },
                    },
                    {
                        "kind": "convert",
                        "id": "c0",
                        "media": "audio",
                        "sample_fmt": "s16",
                        "sample_rate": 48000,
                        "channel_layout": "stereo",
                    },
                    {"kind": "label", "id": "l0", "media": "audio", "as": "aout"},
                ],
                "links": [
                    {
                        "from": {"node": "d0", "pad": 0, "media": "audio"},
                        "to": {"node": "n0", "pad": 0, "media": "audio"},
                    },
                    {
                        "from": {"node": "n0", "pad": 0, "media": "audio"},
                        "to": {"node": "c0", "pad": 0, "media": "audio"},
                    },
                    {
                        "from": {"node": "c0", "pad": 0, "media": "audio"},
                        "to": {"node": "l0", "pad": 0, "media": "audio"},
                    },
                ],
            }
        ],
        "outputs": [
            {
                "id": "out0",
                "url": "out.wav",
                "streams": [
                    {
                        "source": {"graph": "g0", "pad": "aout"},
                        "codec": "pcm_s16le",
                        "rc": {"mode": "default", "two_pass": {"passes": 2, "log_prefix": "ln"}},
                    }
                ],
            }
        ],
    },
)

good(
    "hw-accel-fallback.ir.json",
    {
        "title": "decode on VideoToolbox, encode on VideoToolbox, fall back to libx264",
        "global": {"hw_devices": [{"type": "videotoolbox", "name": "vt0"}]},
        "inputs": [
            {
                "id": "in0",
                "url": "in.mp4",
                "hwaccel": {
                    "name": "videotoolbox",
                    "device": "vt0",
                    "output_format": "videotoolbox_vld",
                    "fallback": ["h264"],
                },
            }
        ],
        "graphs": [
            {
                "id": "g0",
                "nodes": [
                    {
                        "kind": "decode",
                        "id": "d0",
                        "input": "in0",
                        "select": {"kind": "media", "file": "in0", "media": "video", "index": 0},
                    },
                    {
                        "kind": "filter",
                        "id": "n0",
                        "filter": "scale_vt",
                        "options": {"w": "1920", "h": "-2"},
                    },
                    {"kind": "label", "id": "l0", "media": "video", "as": "vout"},
                ],
                "links": [
                    {
                        "from": {"node": "d0", "pad": 0, "media": "video"},
                        "to": {"node": "n0", "pad": 0, "media": "video"},
                    },
                    {
                        "from": {"node": "n0", "pad": 0, "media": "video"},
                        "to": {"node": "l0", "pad": 0, "media": "video"},
                    },
                ],
                "hw_device": "vt0",
            }
        ],
        "target": {
            "ffmpeg_version": "9.0.2",
            "config_hash": "sha256:d5c46877044dc47c",
            "census_fingerprint": "sha256:1a2b3c4d5e6f7081",
            "license_class": "GPL",
            "requires": [
                {"kind": "encoder", "name": "h264_videotoolbox"},
                {"kind": "hwaccel", "name": "videotoolbox"},
                {"kind": "filter", "name": "scale_vt"},
            ],
        },
        "outputs": [
            {
                "id": "out0",
                "url": "out.mp4",
                "streams": [
                    {
                        "source": {"graph": "g0", "pad": "vout"},
                        "codec": "h264_videotoolbox",
                        "options": {"b": "6M", "profile": "high"},
                        "rc": {"mode": "abr", "bitrate": "6M"},
                        "bitstream_filters": [],
                    },
                    {
                        "source": {"select": {"kind": "media", "file": "in0", "media": "audio"}},
                        "codec": "copy",
                    },
                ],
            }
        ],
        "notes": "hw_frames_ctx flows decode -> scale_vt -> encoder; the convert node is "
        "absent on purpose, because pulling a frame to system memory here is the "
        "performance bug this pipeline exists to avoid.",
    },
)

good(
    "remux-copy-bsf.ir.json",
    {
        "title": "remux without re-encoding: select, copy, bitstream-filter, attach a font",
        "inputs": [{"id": "in0", "url": "in.ts"}],
        "outputs": [
            {
                "id": "out0",
                "url": "out.mp4",
                "format": "mp4",
                "mappings": [
                    {"select": {"kind": "media", "file": "in0", "media": "video", "index": 0}},
                    {"select": {"kind": "media", "file": "in0", "media": "audio", "index": 0}},
                    {
                        "select": {"kind": "media", "file": "in0", "media": "subtitle"},
                        "negate": False,
                    },
                ],
                "streams": [
                    {
                        "source": {
                            "select": {"kind": "media", "file": "in0", "media": "video", "index": 0}
                        },
                        "codec": "copy",
                        "bitstream_filters": [
                            {"filter": "h264_mp4toannexb", "options": {"aud": "1"}}
                        ],
                        "copy_prior_to_seek": True,
                    },
                    {
                        "source": {
                            "select": {"kind": "media", "file": "in0", "media": "audio", "index": 0}
                        },
                        "codec": "copy",
                        "bitstream_filters": [{"filter": "aac_adtstoasc"}],
                        "language": "eng",
                    },
                ],
                "attachments": [{"file": "Inter.woff2", "mime": "font/woff2", "name": "Inter"}],
                "map_chapters": "in0",
                "map_metadata": [{"from": "in0", "kind": "global"}],
                "options": {"movflags": "+faststart+write_colr"},
            }
        ],
    },
)

good(
    "segment-muxer.ir.json",
    {
        "title": "HLS: muxer-private options are the surface, not a special case",
        "inputs": [{"id": "in0", "url": "in.mp4"}],
        "outputs": [
            {
                "id": "out0",
                "url": "out/manifest.m3u8",
                "format": "hls",
                "options": {
                    "hls_time": "4",
                    "hls_list_size": "0",
                    "hls_flags": "independent_segments",
                    "hls_segment_type": "fmp4",
                    "hls_segment_filename": "out/seg-%05d.m4s",
                    "hls_playlist_type": "vod",
                },
                "streams": [
                    {
                        "source": {"select": {"kind": "media", "file": "in0", "media": "video"}},
                        "codec": "copy",
                        "force_key_frames": {"at": ["0", "4", "8"], "min_interval": "4s"},
                    },
                    {
                        "source": {"select": {"kind": "media", "file": "in0", "media": "audio"}},
                        "codec": "copy",
                    },
                ],
            }
        ],
    },
)

good(
    "escape-hatch.ir.json",
    {
        "title": "leaving the model: a raw filter node, raw per-file argv, raw global argv",
        "inputs": [
            {
                "id": "in0",
                "url": "udp://239.0.0.1:5000",
                "format": "mpegts",
                "options": {"buffer_size": "4194304", "fifo_size": "1024"},
                "raw": ["-readrate", "1"],
            }
        ],
        "graphs": [
            {
                "id": "g0",
                "nodes": [
                    {
                        "kind": "decode",
                        "id": "d0",
                        "input": "in0",
                        "select": {"kind": "media", "file": "in0", "media": "video", "index": 0},
                    },
                    {
                        "kind": "raw_filter",
                        "id": "x0",
                        "source": "tmix=frames=5:weights='1 1 1 1 1',nlmeans=s=3:p=7:r=5",
                        "input_pads": 1,
                        "output_pads": 1,
                    },
                    {"kind": "label", "id": "l0", "media": "video", "as": "vout"},
                ],
                "links": [
                    {
                        "from": {"node": "d0", "pad": 0, "media": "video"},
                        "to": {"node": "x0", "pad": 0, "media": "video"},
                    },
                    {
                        "from": {"node": "x0", "pad": 0, "media": "video"},
                        "to": {"node": "l0", "pad": 0, "media": "video"},
                    },
                ],
            }
        ],
        "outputs": [
            {
                "id": "out0",
                "url": "out.mp4",
                "streams": [
                    {
                        "source": {"graph": "g0", "pad": "vout"},
                        "codec": "libx264",
                        "rc": {"mode": "crf", "crf": 18},
                    }
                ],
                "raw": ["-movflags", "+faststart"],
            }
        ],
        "raw_argv": {"post": ["-max_muxing_queue_size", "9999"]},
        "notes": "The raw nodes keep validating (graph parse) and keep serializing; the "
        "libav* backend refuses this document with EscapeHatchUnsupported, and says "
        "so at validate time, not 40% into the encode.",
    },
)

bad(
    "seek-to-and-duration.ir.json",
    {
        "inputs": [
            {
                "id": "in0",
                "url": "in.mp4",
                "seek": {"at": "10s", "to": "15s", "duration": "5s", "mode": "exact"},
            }
        ],
        "outputs": [
            {
                "id": "out0",
                "url": "o.mp4",
                "streams": [{"source": {"select": {"kind": "all", "file": "in0"}}}],
            }
        ],
    },
)

bad(
    "rc-crf-without-value.ir.json",
    {
        "inputs": [{"id": "in0", "url": "in.mp4"}],
        "outputs": [
            {
                "id": "out0",
                "url": "o.mp4",
                "streams": [
                    {
                        "source": {"select": {"kind": "all", "file": "in0"}},
                        "codec": "libx264",
                        "rc": {"mode": "crf"},
                    }
                ],
            }
        ],
    },
)

bad(
    "rc-cbr-missing-fields.ir.json",
    {
        "inputs": [{"id": "in0", "url": "in.mp4"}],
        "outputs": [
            {
                "id": "out0",
                "url": "o.mp4",
                "streams": [
                    {
                        "source": {"select": {"kind": "all", "file": "in0"}},
                        "codec": "libx264",
                        "rc": {"mode": "cbr", "bitrate": "4M"},
                    }
                ],
            }
        ],
    },
)

bad(
    "stream-without-source.ir.json",
    {
        "inputs": [{"id": "in0", "url": "in.mp4"}],
        "outputs": [{"id": "out0", "url": "o.mp4", "streams": [{"codec": "libx264"}]}],
    },
)

bad(
    "unknown-top-level-field.ir.json",
    {
        "inputs": [{"id": "in0", "url": "in.mp4"}],
        "outputs": [
            {
                "id": "out0",
                "url": "o.mp4",
                "streams": [{"source": {"select": {"kind": "all", "file": "in0"}}}],
            }
        ],
        "surround_mode": "7.1",
    },
)

bad(
    "graph-node-id-reused.ir.json",
    {
        "inputs": [{"id": "in0", "url": "in.mp4"}],
        "graphs": [
            {
                "id": "g0",
                "nodes": [
                    {
                        "kind": "decode",
                        "id": "d0",
                        "input": "in0",
                        "select": {"kind": "media", "file": "in0", "media": "video"},
                    },
                    {"kind": "filter", "id": "d0", "filter": "scale", "options": {"w": "640"}},
                ],
                "links": [],
            }
        ],
        "outputs": [
            {
                "id": "out0",
                "url": "o.mp4",
                "streams": [{"source": {"select": {"kind": "all", "file": "in0"}}}],
            }
        ],
    },
)

bad(
    "link-to-unknown-node.ir.json",
    {
        "inputs": [{"id": "in0", "url": "in.mp4"}],
        "graphs": [
            {
                "id": "g0",
                "nodes": [
                    {
                        "kind": "decode",
                        "id": "d0",
                        "input": "in0",
                        "select": {"kind": "media", "file": "in0", "media": "video"},
                    },
                    {"kind": "label", "id": "l0", "media": "video", "as": "v"},
                ],
                "links": [{"from": {"node": "d0"}, "to": {"node": "ghost"}}],
            }
        ],
        "outputs": [
            {
                "id": "out0",
                "url": "o.mp4",
                "streams": [{"source": {"select": {"kind": "all", "file": "in0"}}}],
            }
        ],
    },
)

bad(
    "graph-pad-unexported.ir.json",
    {
        "inputs": [{"id": "in0", "url": "in.mp4"}],
        "graphs": [
            {
                "id": "g0",
                "nodes": [
                    {
                        "kind": "decode",
                        "id": "d0",
                        "input": "in0",
                        "select": {"kind": "media", "file": "in0", "media": "video"},
                    },
                    {"kind": "label", "id": "l0", "media": "video", "as": "vout"},
                ],
                "links": [],
            }
        ],
        "outputs": [
            {
                "id": "out0",
                "url": "o.mp4",
                "streams": [{"source": {"graph": "g0", "pad": "nomatch"}, "codec": "libx264"}],
            }
        ],
    },
)

bad(
    "bad-ir-version.ir.json",
    {
        "ir_version": "2.0.0",
        "inputs": [{"id": "in0", "url": "in.mp4"}],
        "outputs": [
            {
                "id": "out0",
                "url": "o.mp4",
                "streams": [{"source": {"select": {"kind": "all", "file": "in0"}}}],
            }
        ],
    },
)

bad(
    "selector-bad-media.ir.json",
    {
        "inputs": [{"id": "in0", "url": "in.mp4"}],
        "outputs": [
            {
                "id": "out0",
                "url": "o.mp4",
                "streams": [
                    {"source": {"select": {"kind": "media", "file": "in0", "media": "midi"}}}
                ],
            }
        ],
    },
)


def main() -> None:
    BAD.mkdir(parents=True, exist_ok=True)
    for name, doc in GOOD_DOCS.items():
        (GOOD / name).write_text(json.dumps(doc, indent=2) + "\n")
    for name, doc in BAD_DOCS.items():
        (BAD / name).write_text(json.dumps(doc, indent=2) + "\n")
    print(f"wrote {len(GOOD_DOCS)} examples and {len(BAD_DOCS)} negative cases")


if __name__ == "__main__":
    main()
