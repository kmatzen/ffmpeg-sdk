#!/usr/bin/env python3
"""Capability census + coverage gate for the FFmpeg Pipeline IR.

This is the artifact that turns "preserves all of ffmpeg" from a marketing
claim into a CI check. It reads the *live* ffmpeg build (never a document),
enumerates the whole surface, and joins it against the ledger.

Gate rules (any one fails the run):
  G1  every CLI option in `ffmpeg -h full` is classified in the ledger;
  G2  every `cli-only` ledger entry names the IR field that carries it;
  G3  every capability (codec/format/filter/bsf/protocol/hwaccel/pix_fmt/
      sample_fmt/layout) is reachable through a declared IR path;
  G4  the census fingerprint of the build is recorded, so a build upgrade
      that adds surface cannot pass unnoticed.

    python3 tools/census.py report [--json out.json]
    python3 tools/census.py gate            # exit non-zero on any gate failure
    python3 tools/census.py fingerprint     # build identity, for the IR's target block

Exit codes: 0 pass, 1 gate failure, 2 ffmpeg unusable.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LEDGER_PATH = ROOT / "ledger" / "ledger.json"


def ffmpeg(args: list[str]) -> str:
    p = subprocess.run(
        ["ffmpeg", "-hide_banner", *args],
        capture_output=True,
        text=True,
    )
    # ffmpeg exits non-zero for -h full on some builds; the help text is what we want.
    return p.stdout


# CLI options: the `-h full` table, which ends where per-object AVOption tables begin.

OPT_RE = re.compile(r"^(-[^\s\[:]+)(\[[^\]]*\])?(\s|$)")
SECTION_RE = re.compile(r"^[A-Z][A-Za-z /-]*:\s*$")
STOP_RE = re.compile(r"^[A-Za-z].*AVOptions:\s*$")


def cli_options() -> list[dict]:
    lines = ffmpeg(["-h", "full"]).splitlines()
    out: list[dict] = []
    section = "preamble"
    for line in lines:
        if STOP_RE.match(line):
            break
        if SECTION_RE.match(line) and not line.startswith("-"):
            section = line.rstrip(":").strip()
            continue
        m = OPT_RE.match(line)
        if not m:
            continue
        name = m.group(1)
        per_stream = bool(m.group(2))
        rest = line[m.end() :].strip()
        out.append(
            {
                "name": name,
                "section": section,
                "per_stream": per_stream,
                "help": rest,
            }
        )
    return out


# Capability tables: `-codecs`, `-muxers`, `-filters`, ...


def _rows(
    topic: str, row_re: str, group: int = 1, sep: bool = False, section: str | None = None
) -> list[str]:
    lines = ffmpeg([f"-{topic}"]).splitlines()
    if sep:
        idx = [i for i, ln in enumerate(lines) if re.fullmatch(r" *-+ *", ln)]
        if not idx:
            return []
        lines = lines[idx[-1] + 1 :]
    if section is not None:
        idx = [i for i, ln in enumerate(lines) if ln.strip() == section]
        if not idx:
            return []
        lines = lines[idx[-1] + 2 :]
    rx = re.compile(row_re)
    names: list[str] = []
    for line in lines:
        m = rx.match(line)
        if m:
            names.append(m.group(group))
    return names


# Help dialects differ: codec/muxer write `  -name  <type>`, filters write `   name
# <type>` with no dash, and a sink's array types are `[<int>]`, so the type token is
# the anchor and the dash is not.
OPTION_ROW = re.compile(r"^\s{2,4}-{0,2}([A-Za-z0-9_\-]+)\s+[<\[]{1}")

# `-h full` labels objects with display names that do not join to classes, and lists no
# filter options at all; `-h encoder=libx264` names the class, so this samples per object.

CLI_HELP_KINDS = ("encoder", "decoder", "muxer", "demuxer", "filter")


def cli_object_avoptions(kind: str, name: str) -> tuple[list[str], list[str]]:
    """The options the CLI accepts for one object, and the AVClass names those tables
    printed under: an alias shares the real format's table, and says so in its header."""
    out = ffmpeg(["-hide_banner", "-h", f"{kind}={name}"])
    opts: list[str] = []
    classes: list[str] = []
    in_block = False
    for line in out.splitlines():
        if line.endswith("AVOptions:"):
            classes.append(line[: -len(" AVOptions:")].strip())
            in_block = True
            continue
        if not in_block:
            continue
        if line.strip() and not line.startswith("  "):
            in_block = False
            continue
        m = OPTION_ROW.match(line)
        if m:
            opts.append(m.group(1))
    return opts, classes


def sample(cap: dict, n: int) -> list[tuple[str, str]]:
    """First n of each kind, sorted: deterministic, so the gate fails the same way
    twice and a flake cannot hide behind a reshuffle."""
    pick = {
        "encoder": cap["encoders"],
        "decoder": cap["decoders"],
        "muxer": cap["formats"],
        "demuxer": cap["formats"],
        "filter": cap["filters"],
    }
    return [(k, name) for k in CLI_HELP_KINDS for name in sorted(pick[k])[:n]]


def cli_vs_probe(cap: dict, probe_rows: list[dict], n: int) -> dict:
    by_class: dict[tuple[str, str], set[str]] = {}
    by_obj: dict[tuple[str, str], set[str]] = {}
    for r in probe_rows:
        if r["option"] == "-":  # the object exists and has no options; not an option
            continue
        by_class.setdefault((r["object_kind"], r["class"]), set()).add(r["option"])
        by_obj.setdefault((r["object_kind"], r["object"]), set()).add(r["option"])
    checked = 0
    missing: list[str] = []
    silent: list[str] = []
    for kind, name in sample(cap, n):
        cli, classes = cli_object_avoptions(kind, name)
        have = set()
        for cls in classes:
            have |= by_class.get((kind, cls), set())
        have |= by_obj.get((kind, name), set())
        if not cli:
            if have:
                silent.append(f"{kind}={name}")
            continue
        checked += len(cli)
        missing += [f"{kind}:{name}:{o}" for o in cli if o not in have]
    return {
        "sample_per_kind": n,
        "objects_checked": len(sample(cap, n)),
        "cli_rows_checked": checked,
        "cli_rows_missing_from_probe": sorted(missing),
        "objects_silent_in_cli_with_probe_options": sorted(silent),
    }


def parse_probe(path: str) -> tuple[list[dict], dict]:
    """tools/av_probe.c's TSV. option == "-" means the object exists and has no
    AVOptions, a real state (a bare source filter) that stays visible."""
    rows: list[dict] = []
    meta: dict = {}
    with open(path, encoding="utf-8") as fh:
        for i, line in enumerate(fh, 1):
            line = line.rstrip("\n")
            if line.startswith("# av_probe"):
                f = line.split("\t")
                # the versions only: the fingerprint covers the surface, and an
                # absolute path would make the ledger machine-specific
                meta = {"ffmpeg": f[1], "libs": f[2:]}
                continue
            f = line.split("\t")
            if len(f) != 14:
                raise SystemExit(f"{path}:{i}: expected 14 tab-separated columns, got {len(f)}")
            rows.append(
                {
                    "object_kind": f[0],
                    "object": f[1],
                    "class": f[2],
                    "option": f[3],
                    "type": f[4],
                    "default": f[5],
                    "default_src": f[6],
                    "min": f[7],
                    "max": f[8],
                    "unit": f[9],
                    "help": f[10].replace("\\t", "\t").replace("\\n", "\n"),
                    "flags": int(f[11]),
                    "type_int": f[12],
                    "offset": int(f[13]),
                }
            )
    if not meta:
        raise SystemExit(f"{path}: no '# av_probe' version line")
    if not rows:
        raise SystemExit(f"{path}: header only")
    return rows, meta


PROBE_KINDS = {
    "encoder": "encoder",
    "decoder": "decoder",
    "muxer": "muxer",
    "demuxer": "demuxer",
    "bsf": "bsf",
    "device": "demuxer",
}

# Internal-header option types have no public name; typed opaque, and the cap is loud.
UNKNOWN_TYPE_CAP = 40


def probe_summary(rows: list[dict], meta: dict, cli_filters: list[str]) -> dict:
    probe_filters = {r["object"] for r in rows if r["object_kind"] == "filter"}
    return {
        "source": meta,
        "rows": len(rows),
        "objects": len({(r["object_kind"], r["object"]) for r in rows}),
        "const_rows": sum(1 for r in rows if r["type"] == "const"),
        "filters_in_build": len(cli_filters),
        "filters_covered": len(probe_filters),
        "filters_missing_from_probe": sorted(set(cli_filters) - probe_filters),
        "unknown_type_ints": sorted({r["type_int"] for r in rows if r["type"] == "UNKNOWN"}),
        "options_per_kind": {
            k: sum(1 for r in rows if r["object_kind"] == k)
            for k in sorted({r["object_kind"] for r in rows})
        },
    }


def capabilities() -> dict[str, list[str]]:
    cap: dict[str, list[str]] = {}
    cap["codecs"] = _rows("codecs", r"^\s[DE .A-Z]{6} ([^=]\S+)", 1, sep=True)
    fmt = r"^\s*([DE.]{1,3})\s*([a-z]?)\s+(\S+)"
    cap["muxers"] = _rows("muxers", fmt, 3, sep=True)
    cap["demuxers"] = _rows("demuxers", fmt, 3, sep=True)
    cap["formats"] = sorted(set(cap["muxers"]) | set(cap["demuxers"]))
    cap["protocols"] = _rows("protocols", r"^\s+(\S+)\s*$", 1, sep=True)
    cap["encoders"] = _rows("encoders", r"^\s([A-Z.]{6})\s+(\S+)", 2, sep=True)
    cap["decoders"] = _rows("decoders", r"^\s([A-Z.]{6})\s+(\S+)", 2, sep=True)
    cap["filters"] = _rows("filters", r"^\s{1,2}([TS.]{2})\s+(\S+)\s", 2, sep=True)
    cap["bsfs"] = _rows("bsfs", r"^([a-z0-9_]+)$")
    protos = _rows("protocols", r"^  ([a-z0-9_]+)$")
    cap["protocols"] = sorted(set(protos))
    cap["pix_fmts"] = _rows("pix_fmts", r"^[A-Z.]{5} (\S+)\s", sep=True)
    cap["sample_fmts"] = _rows("sample_fmts", r"^([a-z0-9_]+)\s+\d+")
    cap["devices"] = _rows("devices", r"^\s{1,2}([DE.]{1,2})\s+(\S+)", 2, sep=True)
    cap["channel_layouts"] = _rows(
        "layouts", r"^(\S+)\s+\S", 1, section="Standard channel layouts:"
    )
    hw = ffmpeg(["-hwaccels"]).splitlines()
    cap["hwaccels"] = [ln.strip() for ln in hw[1:] if ln.strip() and not ln.startswith(" ")]
    return {k: sorted(set(v)) for k, v in cap.items()}


def build_identity() -> dict:
    ver = ffmpeg(["-version"]).splitlines()[0]
    cfg = [ln for ln in ffmpeg(["-version"]).splitlines() if ln.startswith("configuration:")]
    config = cfg[0] if cfg else ""
    return {
        "ffmpeg_version": ver.split()[2],
        "version_line": ver,
        "config_flags": config.replace("configuration: ", ""),
        "config_hash": "sha256:" + hashlib.sha256(config.encode()).hexdigest()[:16],
    }


def fingerprint(cap: dict, opts: list[dict], probe_meta: dict | None = None) -> str:
    blob = json.dumps(
        {
            "cap": {k: v for k, v in sorted(cap.items())},
            "cli": sorted(o["name"] for o in opts),
            "probe": probe_meta,
        },
        sort_keys=True,
    )
    return "sha256:" + hashlib.sha256(blob.encode()).hexdigest()[:16]


# Ledger join + gates G1-G4 (contract in the module docstring)


@dataclass
class Gates:
    failures: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def fail(self, msg: str) -> None:
        self.failures.append(msg)

    def note(self, msg: str) -> None:
        self.notes.append(msg)


def run_gates(cap: dict, opts: list[dict], ledger: dict) -> Gates:
    g = Gates()
    entries = ledger["cli_options"]
    by_name = {e["name"]: e for e in entries}

    # G1 - every live CLI option is classified.
    for o in opts:
        e = by_name.get(o["name"])
        if e is None:
            g.fail(f"G1 unclassified CLI option {o['name']} (section: {o['section']})")
            continue
        if e["class"] not in ledger["classes"]:
            g.fail(f"G1 {o['name']}: unknown ledger class {e['class']!r}")

    # G1b - a row for an option the build does not have hides a rename.
    live_names = {o["name"] for o in opts}
    for e in entries:
        if e["name"] not in live_names:
            g.fail(
                f"G1 ledger row {e['name']} is not in this build: it is a stale row, "
                "and a stale row reads as coverage for a renamed option"
            )

    # G2 - cli-only must name where it lives.
    for e in entries:
        if e["class"] == "cli-only" and not e.get("ir_field"):
            g.fail(f"G2 cli-only {e['name']} names no ir_field")
        if e["class"] == "cli-only" and not e.get("reason"):
            g.fail(f"G2 cli-only {e['name']} names no reason")

    # G3 - declared IR path, and a census that actually read something
    paths = ledger["capability_paths"]
    for kind, names in cap.items():
        if kind not in paths:
            g.fail(f"G3 no declared IR path for capability class {kind}")
            continue
        spec = paths[kind]
        if spec.get("mode") == "alias_of":
            other = cap.get(spec["alias_of"], [])
            if not names:
                g.fail(f"G3 census read 0 {kind}: parser rot, not an empty surface")
            for n in names:
                if n not in other:
                    g.fail(f"G3 {kind} {n} is not in {spec['alias_of']}")
            continue
        if not names:
            g.fail(
                f"G3 census read 0 {kind} from the live build: parser rot, not an "
                "empty surface. Probe `ffmpeg -<class>` and fix tools/census.py."
            )
        if spec.get("alias_of"):
            other = cap.get(spec["alias_of"], [])
            for n in names:
                if n not in other:
                    g.fail(
                        f"G3 {kind} {n} is not in {spec['alias_of']}: the ledger says "
                        f"every {kind} is a {spec['alias_of']}, and that is the claim "
                        "this check exists to keep true"
                    )
            continue
        expected = spec.get("expected_count")
        if expected is not None and expected != len(names):
            g.fail(f"G3 {kind}: build has {len(names)}, ledger records {expected}")
        if spec.get("mode") == "open_ended":
            for n in spec.get("items", []):
                if n not in names:
                    g.fail(f"G3 {kind} {n} is curated in the ledger but absent from the build")
        else:
            for n in names:
                if n not in spec.get("items", []):
                    g.fail(f"G3 {kind} {n} has no IR path")
        for n in spec.get("exceptions", {}):
            if n not in names:
                g.note(f"G3 {kind} exception {n} not present in this build")
    for kind in paths:
        if kind not in cap:
            g.fail(f"G3 ledger declares capability class {kind} the census does not read")

    # G4 - fingerprint is recorded.
    fp = fingerprint(cap, opts)
    if ledger.get("census_fingerprint") != fp:
        g.fail(
            f"G4 census fingerprint drift: build says {fp}, ledger records "
            f"{ledger.get('census_fingerprint')}. A build upgrade changed the surface: "
            "review the diff, then re-run `python3 tools/make_ledger.py`, which records "
            "the fingerprint the census reports."
        )
    return g


def probe_gates(pr: dict | None, build_version: str) -> Gates:
    g = Gates()
    if pr is None:
        g.fail(
            "G5 no libav* probe: run tools/build_probe.sh. Without it the census has "
            "no filter options, which is the ceiling SPEC.md §7 exists to close"
        )
        return g
    deep = pr.get("cli_vs_probe") or {}
    if deep.get("cli_rows_checked", 0) == 0:
        g.fail(
            "G5 the CLI per-object help sampled 0 AVOptions: parser rot in "
            "census.py cli_object_avoptions(), not an empty surface"
        )
    if deep.get("objects_silent_in_cli_with_probe_options"):
        s_ = deep["objects_silent_in_cli_with_probe_options"]
        g.fail(
            f"G5 {len(s_)} sampled objects have probe AVOptions while the CLI help "
            f"printed none ({', '.join(s_[:5])}): the help parser is out of date, "
            "or the probe table shows options the CLI cannot take"
        )
    if deep.get("cli_rows_missing_from_probe"):
        miss = deep["cli_rows_missing_from_probe"]
        g.fail(
            f"G5 {len(miss)} of {deep['cli_rows_checked']} CLI AVOptions in the "
            f"sample are absent from the probe, so a surface generated from the "
            f"probe would be smaller than the CLI's: {', '.join(miss[:6])}"
        )
    if pr["source"]["ffmpeg"] != build_version:
        g.fail(
            f"G5 probe linked ffmpeg {pr['source']['ffmpeg']}, the CLI census is "
            f"{build_version}: two builds, so the surfaces are not comparable"
        )
    gap = pr["filters_missing_from_probe"]
    if gap:
        g.fail(
            f"G6 probe misses {len(gap)} filters the CLI lists "
            f"({', '.join(gap[:6])}): the filter surface is why the probe exists"
        )
    unknown = pr["unknown_type_ints"]
    if len(unknown) > UNKNOWN_TYPE_CAP:
        g.fail(
            f"G7 {len(unknown)} option types have no public name (ints "
            f"{', '.join(unknown[:8])}), over the cap of {UNKNOWN_TYPE_CAP}: the "
            "probe's type table needs new cases from libavutil/opt.h"
        )
    if deep.get("cli_rows_checked"):
        g.note(
            f"G5 the CLI's {deep['cli_rows_checked']} sampled AVOptions (over "
            f"{deep['objects_checked']} objects) are a subset of the probe's "
            f"{pr['rows']} rows over {pr['objects']} objects"
        )
    g.note(
        f"G6 probe covers all {pr['filters_covered']} filters; "
        f"{pr['const_rows']} const rows are the generated enums"
    )
    if unknown:
        g.note(
            f"G7 {len(unknown)} internal option types (ints {', '.join(unknown)}) "
            f"are under the cap of {UNKNOWN_TYPE_CAP}: typed opaque in the schema"
        )
    return g


def snapshot(probe_path: str | None = None, deep: int = 0) -> dict:
    cap = capabilities()
    opts = cli_options()
    probe = None
    probe_meta = None
    if probe_path:
        rows, probe_meta = parse_probe(probe_path)
        probe = probe_summary(rows, probe_meta, cap["filters"])
        probe["rows_detail"] = rows
        if deep:
            probe["cli_vs_probe"] = cli_vs_probe(cap, rows, deep)
    return {
        "build": build_identity(),
        "census_fingerprint": fingerprint(cap, opts, probe_meta),
        "counts": {
            **{k: len(v) for k, v in sorted(cap.items())},
            "cli_options": len(opts),
        },
        "capabilities": cap,
        "cli_options": opts,
        "probe": probe,
    }


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("cmd", choices=["report", "gate", "fingerprint", "dump"])
    ap.add_argument("--json", metavar="PATH", help="write the full snapshot as JSON")
    ap.add_argument("--ledger", default=str(LEDGER_PATH))
    ap.add_argument(
        "--probe",
        default=str(ROOT / "build" / "av_probe.tsv"),
        help="TSV from tools/build_probe.sh",
    )
    ap.add_argument(
        "--no-probe",
        action="store_true",
        help="skip the libav* probe; the gate then fails, on purpose",
    )
    ap.add_argument(
        "--deep",
        type=int,
        default=0,
        metavar="N",
        help="check N objects per kind against `ffmpeg -h <kind>=<name>`; "
        "the gate uses it, and it costs one CLI call per object",
    )
    args = ap.parse_args(argv)

    deep = args.deep or (12 if args.cmd == "gate" else 0)
    snap = snapshot(None if args.no_probe else args.probe, deep)
    if args.json:
        Path(args.json).write_text(json.dumps(snap, indent=2) + "\n")

    ledger = json.loads(Path(args.ledger).read_text()) if Path(args.ledger).exists() else None

    if args.cmd == "fingerprint":
        print(snap["census_fingerprint"])
        return 0

    if args.cmd == "dump":
        print(json.dumps(snap, indent=2))
        return 0

    c = snap["counts"]
    print(f"build      ffmpeg {snap['build']['ffmpeg_version']}  {snap['build']['config_hash']}")
    print(
        f"license    {'GPL' if '--enable-gpl' in snap['build']['config_flags'] else 'LGPL'} build"
    )
    print(f"fingerprint {snap['census_fingerprint']}")
    print("surface    " + "  ".join(f"{k}={v}" for k, v in c.items()))
    pr = snap.get("probe")
    if pr:
        deep = pr.get("cli_vs_probe") or {}
        print(
            f"probe      {pr['rows']} AVOptions over {pr['objects']} objects  "
            f"filters {pr['filters_covered']}/{pr['filters_in_build']}  "
            f"const {pr['const_rows']}"
            + (
                f"  CLI sample {deep.get('cli_rows_checked', 0)} rows"
                if deep
                else "  (no --deep CLI sample)"
            )
        )
    else:
        print("probe      absent (run tools/build_probe.sh)")

    if args.cmd == "report":
        if ledger:
            by = {}
            for e in ledger["cli_options"]:
                by[e["class"]] = by.get(e["class"], 0) + 1
            print("ledger     " + "  ".join(f"{k}={v}" for k, v in sorted(by.items())))
        return 0

    if ledger is None:
        print(f"gate: no ledger at {args.ledger}", file=sys.stderr)
        return 2
    g = run_gates(snap["capabilities"], snap["cli_options"], ledger)
    pg = probe_gates(snap.get("probe"), snap["build"]["ffmpeg_version"])
    g.failures += pg.failures
    g.notes += pg.notes
    for n in g.notes:
        print(f"note  {n}")
    for f in g.failures[:60]:
        print(f"FAIL  {f}")
    if len(g.failures) > 60:
        print(f"FAIL  ... and {len(g.failures) - 60} more")
    if g.failures:
        print(f"\ngate: RED ({len(g.failures)} failures)")
        return 1
    print(
        f"\ngate: GREEN  {c['cli_options']} CLI options classified, "
        f"{sum(c[k] for k in ('codecs', 'formats', 'filters', 'bsfs', 'protocols'))} capabilities covered"
        + (f", {pr['rows']} AVOptions probed from libav*" if pr else "")
    )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
