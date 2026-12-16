#!/usr/bin/env python3
"""Generate ledger/ledger.json and LEDGER.md from the live ffmpeg census.

The ledger is the completeness proof: every option and capability the pinned
build exposes is classified, and `census.py gate` fails when the build grows
surface the ledger has not accounted for. Run this after a build upgrade, fix
the new rows, and commit both files.

    python3 tools/make_ledger.py            # write ledger.json + LEDGER.md
    python3 tools/make_ledger.py --check     # fail if the ledger is stale
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import census  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
OUT_JSON = ROOT / "ledger" / "ledger.json"
OUT_MD = ROOT / "LEDGER.md"

CLASSES = {
    "ir-field": ("First-class field of the pipeline IR", "SPEC.md §3, ir/README.md"),
    "avoption": (
        "Passed to ffmpeg via an AVOption dictionary in the IR (typed by the probed surface)",
        "SPEC.md §4",
    ),
    "alias": (
        "CLI alias of another switch; parsed and preserved via spelling fields",
        "SPEC.md §9",
    ),
    "cli-only": (
        "No libav* equivalent; declares an IR field and how the planned libav* backend emulates it",
        "SPEC.md §7",
    ),
    "meta": (
        "Not pipeline data; exposed as an SDK/runtime API instead of IR",
        "SPEC.md §8",
    ),
    "out-of-scope": (
        "Deliberately omitted from the IR; replaced by the SDK feature named in `replaces`",
        "SPEC.md §11",
    ),
}

# name -> (class, ir_field | alias_of | replaces, alias_of?, emulation?, reason)
# positional: the 2nd slot means a different thing per class, see build_ledger()
CLI: dict[str, tuple] = {
    # ffmpeg help section: "Print help / information / capabilities" + "Advanced information".
    "-L": ("meta", "capabilities.license()"),
    "-license": ("meta", "capabilities.license()"),
    "-h": ("meta", "capabilities.describe()"),
    "-?": ("meta", "capabilities.describe()"),
    "-help": ("meta", "capabilities.describe()"),
    "--help": ("alias", "-h"),
    "-version": ("meta", "capabilities.build()"),
    "-buildconf": ("meta", "capabilities.build()"),
    "-muxers": ("meta", "capabilities.formats()"),
    "-demuxers": ("meta", "capabilities.formats()"),
    "-formats": ("meta", "capabilities.formats()"),
    "-devices": ("meta", "capabilities.devices()"),
    "-decoders": ("meta", "capabilities.decoders()"),
    "-encoders": ("meta", "capabilities.encoders()"),
    "-codecs": ("meta", "capabilities.codecs()"),
    "-filters": ("meta", "capabilities.filters()"),
    "-bsfs": ("meta", "capabilities.bsfs()"),
    "-protocols": ("meta", "capabilities.protocols()"),
    "-hwaccels": ("meta", "capabilities.hwaccels()"),
    "-pix_fmts": ("meta", "capabilities.pix_fmts()"),
    "-layouts": ("meta", "capabilities.channel_layouts()"),
    "-sample_fmts": ("meta", "capabilities.sample_fmts()"),
    "-dispositions": ("meta", "capabilities.dispositions()"),
    "-colors": ("meta", "capabilities.colors()"),
    "-sources": ("meta", "capabilities.filter_pads()"),
    "-sinks": ("meta", "capabilities.filter_pads()"),
    "-v": ("meta", "run(log_level=...)"),
    "-loglevel": ("meta", "run(log_level=...)"),
    "-report": ("meta", "run(log_file=...)"),
    "-hide_banner": ("meta", "run(quiet=...)"),
    "-stdin": ("meta", "run(attach_stdin=...)"),
    "-y": (
        "cli-only",
        "outputs[].on_exists",
        None,
        "emulate",
        "the CLI stats the output path before opening it; libavformat opens over an "
        "existing file, so the check is SDK-side work",
    ),
    "-n": (
        "cli-only",
        "outputs[].on_exists",
        None,
        "emulate",
        "same existence check as -y, opposite verdict",
    ),
    "-print_graphs": ("out-of-scope", "ir.dump() is the graph, and it is data"),
    "-print_graphs_file": ("out-of-scope", "ir.dump() is the graph, and it is data"),
    "-print_graphs_format": ("out-of-scope", "ir.dump(format=...) is the graph"),
    # ffmpeg help section: "Advanced global options".
    "-max_alloc": ("avoption", "global.options"),
    "-cpuflags": ("avoption", "global.options"),
    "-cpucount": ("avoption", "global.options"),
    "-keep_metadata": ("ir-field", "outputs[].streams[].keep_metadata[]"),
    "-benchmark": ("out-of-scope", "run() receipt carries per-stage timings"),
    "-benchmark_all": ("out-of-scope", "run() receipt carries per-stage timings"),
    "-progress": (
        "cli-only",
        "progress",
        None,
        "native",
        "the CLI writes `-progress` to a url; in-process the same numbers come "
        "from the muxer/codec stats callbacks, so the CLI backend passes the flag "
        "and the libav backend serves events natively",
    ),
    "-timelimit": (
        "cli-only",
        "global.cpu_time_limit",
        None,
        "emulate",
        "the CLI sets RLIMIT_CPU on itself; an SDK sets it on the worker process",
    ),
    "-dump": ("out-of-scope", "run(packet_dump=path) writes the same packet trace"),
    "-hex": ("out-of-scope", "run(packet_dump=path, hex=True)"),
    "-debug_ts": ("out-of-scope", "the timestamp trace is a run() debug mode"),
    "-stats": ("out-of-scope", "run() events carry per-frame encoding stats"),
    "-stats_period": ("ir-field", "progress.period"),
    "-max_error_rate": ("ir-field", "inputs[].max_error_rate"),
    "-xerror": ("ir-field", "global.abort_on"),
    "-abort_on": ("ir-field", "global.abort_on"),
    "-frame_drop_threshold": ("ir-field", "global.frame_drop_threshold"),
    "-ignore_unknown": ("ir-field", "inputs[].ignore_unknown"),
    "-copy_unknown": ("ir-field", "inputs[].copy_unknown"),
    "-recast_media": ("ir-field", "inputs[].recast_media"),
    "-bitexact": ("avoption", "global.options"),
    "-copyts": ("ir-field", "global.timestamps.copyts"),
    "-start_at_zero": ("ir-field", "global.timestamps.start_at_zero"),
    "-copytb": ("ir-field", "global.timestamps.copytb"),
    "-dts_delta_threshold": ("avoption", "global.options"),
    "-dts_error_threshold": ("avoption", "global.options"),
    "-vstats": ("out-of-scope", "run(frame_stats=path) writes the same per-frame record"),
    "-vstats_file": ("out-of-scope", "run(frame_stats=path)"),
    "-vstats_version": ("out-of-scope", "run(frame_stats=...) schema is versioned in the SDK"),
    "-sdp_file": (
        "cli-only",
        "outputs[].sdp_file",
        None,
        "emulate",
        "the CLI prints the muxer's SDP to a file after the run; the SDP is on "
        "the format context, so the libav backend reads it from the muxer",
    ),
    "-init_hw_device": ("ir-field", "global.hw_devices[]"),
    "-filter_hw_device": ("ir-field", "graphs[].hw_device"),
    "-filter_threads": ("ir-field", "graphs[].resources.threads"),
    "-filter_complex_threads": ("ir-field", "graphs[].resources.threads"),
    "-filter_buffered_frames": ("ir-field", "graphs[].resources.buffered_frames"),
    "-filter_complex": ("ir-field", "graphs[]"),
    "-lavfi": ("ir-field", "graphs[]", "-filter_complex"),
    "-auto_conversion_filters": ("ir-field", "graphs[].auto_convert"),
    "-f": ("ir-field", "inputs[].format / outputs[].format"),
    "-t": ("ir-field", "seek.duration"),
    "-to": ("ir-field", "seek.to"),
    "-ss": ("ir-field", "seek.at"),
    # ffmpeg help sections: "Advanced per-file options (input-only)" + the input half of "Per-file".
    "-thread_queue_size": ("ir-field", "inputs[].thread_queue_size"),
    "-sseof": ("ir-field", "inputs[].seek.relative_to_eof"),
    "-seek_timestamp": ("ir-field", "inputs[].seek.by_timestamp"),
    "-accurate_seek": ("ir-field", "inputs[].seek.mode"),
    "-isync": ("ir-field", "inputs[].sync_ref"),
    "-itsoffset": ("ir-field", "inputs[].ts_offset"),
    "-re": ("ir-field", "inputs[].read_rate", "-readrate"),
    "-readrate": ("ir-field", "inputs[].read_rate"),
    "-readrate_initial_burst": ("ir-field", "inputs[].read_rate.initial_burst"),
    "-readrate_catchup": ("ir-field", "inputs[].read_rate.catchup"),
    "-dump_attachment": (
        "cli-only",
        "inputs[].dump_attachment",
        None,
        "emulate",
        "the CLI writes an attached stream to a named file; the payload is "
        "readable from the demuxer, so the libav backend writes it itself",
    ),
    "-stream_loop": ("ir-field", "inputs[].loops"),
    "-find_stream_info": ("ir-field", "inputs[].find_stream_info"),
    # ffmpeg help sections: "Per-file options (output-only)" + its advanced half.
    "-metadata": ("ir-field", "outputs[].metadata"),
    "-map": ("ir-field", "outputs[].streams[].source"),
    "-map_metadata": ("ir-field", "outputs[].map_metadata[]"),
    "-map_chapters": ("ir-field", "outputs[].map_chapters"),
    "-fs": ("ir-field", "outputs[].file_size_limit"),
    "-timestamp": ("ir-field", "outputs[].recording_timestamp"),
    "-program": ("ir-field", "outputs[].programs[]"),
    "-stream_group": ("ir-field", "outputs[].stream_groups[]"),
    "-dframes": ("ir-field", "outputs[].data_frames"),
    "-target": ("ir-field", "outputs[].target"),
    "-shortest": ("ir-field", "outputs[].shortest"),
    "-shortest_buf_duration": ("ir-field", "outputs[].shortest_buf_duration"),
    "-qscale": ("alias", "-q"),
    "-profile": ("avoption", "streams[].options"),
    "-attach": ("ir-field", "outputs[].attachments[]"),
    "-muxdelay": ("ir-field", "outputs[].mux_delay"),
    "-muxpreload": ("ir-field", "outputs[].mux_preload"),
    "-fpre": ("alias", "-pre"),
    # ffmpeg help sections: "Per-stream options" + "Advanced per-stream options".
    "-c": ("ir-field", "streams[].codec"),
    "-reinit_opts": (
        "cli-only",
        "streams[].reinit_at[]",
        None,
        "emulate",
        "the CLI reopens the encoder with new options at the listed timestamps; the "
        "libav backend calls avcodec_open2 at those pts and splices the streams",
    ),
    "-filter": ("ir-field", "streams[].graph"),
    "-codec": ("alias", "-c"),
    "-pre": ("alias", "streams[].preset"),
    "-itsscale": ("avoption", "streams[].options"),
    "-copyinkf": ("ir-field", "streams[].copy_initial_nonkeyframes"),
    "-copypriorss": ("ir-field", "streams[].copy_frames_before_start"),
    "-frames": ("ir-field", "streams[].frames"),
    "-tag": ("avoption", "streams[].options"),
    "-q": ("alias", "streams[].rc.mode=qscale"),
    "-reinit_filter": ("ir-field", "streams[].graph_reinit"),
    "-drop_changed": ("ir-field", "streams[].graph_reinit"),
    "-discard": ("ir-field", "streams[].discard"),
    "-disposition": ("ir-field", "streams[].disposition"),
    "-bits_per_raw_sample": ("avoption", "streams[].options"),
    "-stats_enc_pre": ("out-of-scope", "run() events carry packet stats with a stage tag"),
    "-stats_enc_post": ("out-of-scope", "run() events carry packet stats with a stage tag"),
    "-stats_mux_pre": ("out-of-scope", "run() events carry packet stats with a stage tag"),
    "-stats_enc_pre_fmt": ("out-of-scope", "run() packet stats format is an SDK contract"),
    "-stats_enc_post_fmt": ("out-of-scope", "run() packet stats format is an SDK contract"),
    "-stats_mux_pre_fmt": ("out-of-scope", "run() packet stats format is an SDK contract"),
    "-time_base": ("ir-field", "streams[].timestamps.time_base"),
    "-enc_time_base": ("ir-field", "streams[].timestamps.enc_time_base"),
    "-bsf": ("ir-field", "streams[].bitstream_filters[]"),
    "-max_muxing_queue_size": ("ir-field", "streams[].mux_queue.packets"),
    "-muxing_queue_data_threshold": ("ir-field", "streams[].mux_queue.bytes"),
    # ffmpeg help sections: "Video options" + "Advanced Video options".
    "-stereo3d": (
        "ir-field",
        "streams[].stereo3d",
    ),
    "-r": ("avoption", "streams[].options"),
    "-aspect": ("avoption", "streams[].options"),
    "-vn": ("ir-field", "media_policies.video"),
    "-vcodec": ("alias", "-c:v"),
    "-vf": ("alias", "-filter:v"),
    "-b": ("avoption", "streams[].options"),
    "-vframes": ("alias", "-frames:v"),
    "-fpsmax": ("avoption", "streams[].options"),
    "-pix_fmt": ("avoption", "streams[].options"),
    "-display_rotation": (
        "cli-only",
        "streams[].display_matrix",
        None,
        "emulate",
        "the CLI edits the container's display matrix; the matrix is "
        "stream side data, writable in-process, so it is a typed field "
        "rather than a passthrough",
    ),
    "-display_hflip": (
        "cli-only",
        "streams[].display_matrix",
        None,
        "emulate",
        "same display matrix as -display_rotation",
    ),
    "-display_vflip": (
        "cli-only",
        "streams[].display_matrix",
        None,
        "emulate",
        "same display matrix as -display_rotation",
    ),
    "-mastering_display": ("avoption", "streams[].options"),
    "-content_light": ("avoption", "streams[].options"),
    "-rc_override": ("avoption", "streams[].options"),
    "-timecode": ("ir-field", "streams[].timecode"),
    "-pass": (
        "cli-only",
        "streams[].rc.two_pass.passes",
        None,
        "emulate",
        "two-pass is CLI orchestration: it runs the encode twice and carries a stats "
        "file between them, so the libav backend must run the loop itself",
    ),
    "-passlogfile": (
        "cli-only",
        "streams[].rc.two_pass.log_prefix",
        None,
        "emulate",
        "the stats file the -pass loop carries between runs",
    ),
    "-intra_matrix": ("avoption", "streams[].options"),
    "-inter_matrix": ("avoption", "streams[].options"),
    "-chroma_intra_matrix": ("avoption", "streams[].options"),
    "-vtag": ("alias", "-tag:v"),
    "-fps_mode": ("avoption", "streams[].options"),
    "-force_fps": ("avoption", "streams[].options"),
    "-streamid": ("ir-field", "outputs[].stream_ids"),
    "-force_key_frames": ("ir-field", "streams[].force_key_frames"),
    "-hwaccel": ("ir-field", "inputs[].hwaccel.name"),
    "-hwaccel_device": ("ir-field", "inputs[].hwaccel.device"),
    "-hwaccel_output_format": ("ir-field", "inputs[].hwaccel.output_format"),
    "-autorotate": ("avoption", "streams[].options"),
    "-autoscale": ("avoption", "streams[].options"),
    "-apply_cropping": ("avoption", "streams[].options"),
    "-fix_sub_duration_heartbeat": ("ir-field", "streams[].fix_sub_duration_heartbeat"),
    "-vpre": ("alias", "-pre:v"),
    # ffmpeg help sections: "Audio options" + "Advanced Audio options".
    "-aq": ("alias", "-q:a"),
    "-ar": ("avoption", "streams[].options"),
    "-ac": ("avoption", "streams[].options"),
    "-an": ("ir-field", "media_policies.audio"),
    "-acodec": ("alias", "-c:a"),
    "-ab": ("alias", "-b:a"),
    "-af": ("alias", "-filter:a"),
    "-aframes": ("alias", "-frames:a"),
    "-apad": ("avoption", "streams[].options"),
    "-atag": ("alias", "-tag:a"),
    "-sample_fmt": ("avoption", "streams[].options"),
    "-channel_layout": ("avoption", "streams[].options"),
    "-ch_layout": ("alias", "-channel_layout"),
    "-guess_layout_max": ("avoption", "streams[].options"),
    "-apre": ("alias", "-pre:a"),
    # ffmpeg help sections: "Subtitle options", "Advanced Subtitle options", "Data stream options".
    "-sn": ("ir-field", "media_policies.subtitle"),
    "-scodec": ("alias", "-c:s"),
    "-stag": ("alias", "-tag:s"),
    "-fix_sub_duration": ("ir-field", "streams[].fix_sub_duration"),
    "-canvas_size": ("avoption", "streams[].options"),
    "-spre": ("alias", "-pre:s"),
    "-dcodec": ("alias", "-c:d"),
    "-dn": ("ir-field", "media_policies.data"),
}

CAPABILITY_PATHS = {
    "codecs": {
        "mode": "open_ended",
        "ir_path": "streams[].codec (encoder name), inputs[].options.c (decoder name)",
        "validate_against": "this build's codec list, at build time and at run time",
    },
    "encoders": {
        "mode": "open_ended",
        "ir_path": "streams[].codec",
        "validate_against": "`-encoders` of the pinned build",
    },
    "decoders": {
        "mode": "open_ended",
        "ir_path": "streams[].codec, inputs[].options",
        "validate_against": "`-decoders` of the pinned build",
    },
    "formats": {
        "mode": "open_ended",
        "ir_path": "inputs[].format, outputs[].format (also inferred from url)",
        "validate_against": "`-formats` of the pinned build, the union of the muxing "
        "and demuxing lists",
    },
    "muxers": {
        "mode": "alias_of",
        "alias_of": "formats",
        "ir_path": "outputs[].format",
        "validate_against": "`-muxers` as a subset of `-formats`",
    },
    "demuxers": {
        "mode": "alias_of",
        "alias_of": "formats",
        "ir_path": "inputs[].format",
        "validate_against": "`-demuxers` as a subset of `-formats`",
    },
    "filters": {
        "mode": "open_ended",
        "ir_path": "graphs[].nodes[].filter (typed options from the generated schema), "
        "graphs[].nodes[] kind=raw_filter for an uninterpreted fragment",
        "validate_against": "`-filters` of the pinned build; every option of every one of "
        "them is codegen'd, so no filter is curated in",
    },
    "bsfs": {
        "mode": "open_ended",
        "ir_path": "streams[].bitstream_filters[]",
        "validate_against": "`-bsfs` of the pinned build",
    },
    "protocols": {
        "mode": "open_ended",
        "ir_path": "inputs[].url, outputs[].url (+ inputs[].options protocol_*)",
        "validate_against": "`-protocols` of the pinned build",
        "exceptions": {
            "pipe:": "CLI backend only: the libav backend passes file objects, so a pipe "
            "url is the CLI transport, not pipeline data",
        },
    },
    "pix_fmts": {
        "mode": "open_ended",
        "ir_path": "graphs[].nodes[] kind=convert, streams[].options.pix_fmt",
        "validate_against": "`-pix_fmts` of the pinned build",
    },
    "sample_fmts": {
        "mode": "open_ended",
        "ir_path": "graphs[].nodes[] kind=convert, streams[].options.sample_fmt",
        "validate_against": "`-sample_fmts` of the pinned build",
    },
    "channel_layouts": {
        "mode": "open_ended",
        "ir_path": "graphs[].nodes[] kind=convert, streams[].options.ch_layout",
        "validate_against": "`-layouts` of the pinned build",
    },
    "devices": {
        "mode": "open_ended",
        "ir_path": "inputs[].url + inputs[].format (avfoundation, lavfi, audiotoolbox)",
        "validate_against": "`-devices` of the pinned build",
        "exceptions": {
            "audiotoolbox": "muxer-side device: needs an output device opened by the SDK, "
            "tracked as the one device class with no CLI-parity test yet",
        },
    },
    "hwaccels": {
        "mode": "open_ended",
        "ir_path": "global.hw_devices[], inputs[].hwaccel, graphs[].hw_device",
        "validate_against": "`-hwaccels` of the pinned build",
    },
}


def build_ledger() -> dict:
    snap = census.snapshot()
    live = {o["name"] for o in snap["cli_options"]}
    known = set(CLI)

    missing = sorted(live - known)
    if missing:
        print(f"unclassified CLI options ({len(missing)}):", file=sys.stderr)
        for m in missing:
            o = next(x for x in snap["cli_options"] if x["name"] == m)
            print(f"  {m}  [{o['section']}]  {o['help'][:70]}", file=sys.stderr)
        raise SystemExit(3)

    stale = sorted(known - live)
    entries = []
    for name in sorted(known):
        cls, target, *rest = CLI[name]
        e = {"name": name, "class": cls}
        if cls == "alias":
            e["alias_of"] = target
        elif cls in ("meta", "out-of-scope"):
            e["replaces"] = target
        else:
            e["ir_field"] = target
        if rest:
            alias, emulation, reason = (rest + [None, None, None])[:3]
            if cls == "alias" and alias:
                e["alias_of"] = alias
            if emulation:
                e["emulation"] = emulation
            if reason:
                e["reason"] = reason
        opt = next((o for o in snap["cli_options"] if o["name"] == name), None)
        if opt:
            e["section"] = opt["section"]
            e["per_stream"] = opt["per_stream"]
            e["help"] = opt["help"]
        entries.append(e)

    for kind, spec in CAPABILITY_PATHS.items():
        spec["expected_count"] = len(snap["capabilities"].get(kind, []))

    return {
        "ledger_version": "1.0.0",
        "generated_by": "tools/make_ledger.py",
        "build": snap["build"],
        "census_fingerprint": snap["census_fingerprint"],
        "classes": {k: {"meaning": v[0], "spec": v[1]} for k, v in CLASSES.items()},
        "cli_options": entries,
        "capability_paths": CAPABILITY_PATHS,
        "stale_in_ledger_not_in_build": stale,
    }


def render_md(ledger: dict) -> str:
    counts: dict[str, int] = {}
    for e in ledger["cli_options"]:
        counts[e["class"]] = counts.get(e["class"], 0) + 1
    L = [
        "# CLI Completeness Ledger",
        "",
        "Generated by `tools/make_ledger.py` from `ffmpeg -h full` of the pinned build.",
        "Do not hand-edit this file: classify new options in `tools/make_ledger.py`,",
        "regenerate, and commit both `ledger/ledger.json` and `LEDGER.md`.",
        "",
        f"- **Build:** ffmpeg **{ledger['build']['ffmpeg_version']}** "
        f"(`{ledger['build']['config_hash']}`, "
        f"{'GPL' if '--enable-gpl' in ledger['build']['config_flags'] else 'LGPL'})",
        f"- **Census fingerprint:** `{ledger['census_fingerprint']}`",
        f"- **CLI options classified:** **{len(ledger['cli_options'])}**  "
        + "  ".join(f"`{k}={v}`" for k, v in sorted(counts.items())),
        "",
        "This ledger is the completeness contract for the `ffmpeg` CLI. `tools/census.py gate`",
        "fails if the installed build exposes an unclassified option, retains a stale entry for",
        "a removed option, or has a `cli-only` row without an IR field.",
        "",
        "## Option classes",
        "",
        "| Class | Meaning | Reference |",
        "| --- | --- | --- |",
    ]
    for k, (meaning, spec) in CLASSES.items():
        L.append(f"| `{k}` | {meaning} | {spec} |")

    L += [
        "",
        "## The `cli-only` set (features `libav*` does not provide)",
        "",
        "These options exist because `ffmpeg` is a CLI program: `libav*` has no direct",
        "equivalent. Each entry names the IR field that carries the intent and how the",
        "planned in-process `libav*` backend reproduces it.",
        "",
        "| Option | IR field | `libav*` strategy | Why it is CLI-side |",
        "| --- | --- | --- | --- |",
    ]
    for e in ledger["cli_options"]:
        if e["class"] != "cli-only":
            continue
        L.append(
            f"| `{e['name']}` | `{e['ir_field']}` | {e.get('emulation', '?')} | "
            f"{e.get('reason', '')} |"
        )

    L += [
        "",
        "## Every CLI option",
        "",
        "| option | class | where it lands | per-stream | section |",
        "| --- | --- | --- | --- | --- |",
    ]
    for e in ledger["cli_options"]:
        target = e.get("ir_field") or e.get("alias_of") or e.get("replaces") or ""
        L.append(
            f"| `{e['name']}` | {e['class']} | `{target}` | "
            f"{'yes' if e.get('per_stream') else ''} | {e.get('section', '')} |"
        )

    L += [
        "",
        "## Capability coverage",
        "",
        "A capability class is covered by a *path*, not a list: a name is legal iff the",
        "pinned build lists it, which is what the census reads. Curation would be the",
        "ceiling this project exists to avoid.",
        "",
        "| capability | count in build | IR path | proof |",
        "| --- | --- | --- | --- |",
    ]
    for k, spec in ledger["capability_paths"].items():
        L.append(
            f"| `{k}` | {spec.get('expected_count', '')} | {spec['ir_path']} | "
            f"{spec['validate_against']} |"
        )
    L.append("")
    return "\n".join(L)


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args(argv)
    ledger = build_ledger()
    md = render_md(ledger)
    js = json.dumps(ledger, indent=2) + "\n"
    if a.check:
        same = (
            OUT_JSON.exists()
            and OUT_JSON.read_text() == js
            and OUT_MD.exists()
            and OUT_MD.read_text() == md
        )
        print("ledger up to date" if same else "ledger is STALE: regenerate it")
        return 0 if same else 1
    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(js)
    OUT_MD.write_text(md)
    n = len(ledger["cli_options"])
    print(
        f"wrote {OUT_JSON} and {OUT_MD}  ({n} CLI options, "
        f"{sum(len(v) for v in ledger['capability_paths'].values())} capability paths)"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
