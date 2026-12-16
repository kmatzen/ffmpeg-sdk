"""Pre-flight: ask the build what it can run, before the encode starts. SPEC §5.

`build/av_probe --check-batch` asks libav* the questions ffmpeg asks when it opens a pipeline —
does this muxer exist, does this encoder, does the container accept that codec, can the
encoder produce that pixel format, does the filter graph configure. The answers are the
build's, so they cannot drift from it, and they arrive in milliseconds instead of hours.

    from runtime.preflight import preflight
    verdict = preflight(ir)
    verdict.ok, verdict.checks, verdict.component

This checks the *shape* of a pipeline. Value ranges and enum spellings belong to
`tools/validate_surface.py`; a field ffmpeg emits that the IR does not model is a ledger
gap, not a pre-flight pass.
"""

from __future__ import annotations

import dataclasses
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for p in (ROOT, ROOT / "tools", ROOT / "runtime"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import filters  # noqa: E402  (chain spelling)
import ir_roundtrip as rt  # noqa: E402

PROBE = ROOT / "build" / "av_probe"

# ffmpeg guesses the muxer from the filename the same way; the IR's `format` wins.
EXT_FORMAT = {
    ".mp4": "mp4",
    ".m4v": "mp4",
    ".mov": "mov",
    ".mkv": "matroska",
    ".webm": "webm",
    ".mp3": "mp3",
    ".m4a": "ipod",
    ".aac": "adts",
    ".wav": "wav",
    ".ts": "mpegts",
    ".m2ts": "mpegts",
    ".gif": "gif",
    ".jpg": "image2",
    ".png": "image2",
    ".nut": "nut",
    ".ogg": "ogg",
    ".opus": "ogg",
    ".flac": "flac",
    ".mov.dash": "dash",
}


@dataclasses.dataclass
class Verdict:
    ok: bool
    checks: list = dataclasses.field(default_factory=list)  # (component, reason|"ok")
    detail: str = ""  # libav's own words, for the caller's error report
    ms: float = 0.0

    @property
    def component(self) -> str:
        for comp, reason in self.checks:
            if reason != "ok":
                return comp
        return ""


def _fmt_of(output: dict) -> str:
    if output.get("format"):
        return output["format"]
    url = output.get("url", "")
    if "%d" in url:
        return ""
    suffix = Path(url).suffix.lower()
    return EXT_FORMAT.get(suffix, "")


def _chain_for(graphs: list, stream: dict) -> str:
    """Linear per-stream filter chain if this stream uses one; complex graphs are checked via `graph=`."""
    src = stream.get("source") or {}
    if stream.get("filter_string"):
        return stream["filter_string"]
    gid = src.get("graph")
    if not gid:
        return ""
    chain = rt.linear_chain(graphs, gid)
    return chain if chain is not None else ""


def _graph_segments(g: dict) -> list:
    out = []
    for ids in (g.get("spelling") or {}).get("chains", []):
        by_id = {n["id"]: n for n in g["nodes"]}
        seg = []
        for nid in ids:
            n = by_id[nid]
            nsp = n.get("spelling") or {}
            seg.append(
                filters.chain_string(
                    [
                        (
                            n["filter"],
                            n.get("options") or {},
                            nsp.get("positional", []),
                            nsp.get("aliases", {}),
                        )
                    ]
                )
            )
        out.append(",".join(seg))
    return out


def checks_for(ir: dict) -> list[str]:
    """One `--check` spec per output stream, plus the graph ends it needs.

    Stream copy (`-c copy`) asks for no encoder — nothing is decoded and re-encoded — so
    it contributes no codec check, and the muxer check stays.
    """
    graphs = ir.get("graphs", [])
    specs: list[str] = []
    for o in ir.get("outputs", []):
        fmt = _fmt_of(o)
        for st in o.get("streams", []):
            media = st.get("media") or "video"
            codec = st.get("codec") or ""
            parts = []
            if codec and codec not in ("copy", "none"):
                parts += ["role=encoder", f"codec={codec}"]
                if fmt:
                    parts.append(f"format={fmt}")
                # the IR carries pix_fmt on the stream; raw argv puts it in options
                pix = st.get("pix_fmt") or (st.get("options") or {}).get("pix_fmt")
                if media == "video" and pix:
                    parts.append(f"pix_fmt={pix}")
            elif fmt:
                parts.append(f"format={fmt}")
            chain = _chain_for(graphs, st)
            if chain and ";" not in chain and not chain.startswith("["):
                parts += [f"media={media}", f"filter={chain}"]
            if parts:
                specs.append(" ".join(parts))
    seen, unique = set(), []
    hw_inputs = {
        inp["id"]
        for inp in ir.get("inputs", [])
        if (inp.get("hwaccel") or {}).get("output_format")
    }
    for g in graphs:
        gid = g.get("id")
        if rt.linear_chain(graphs, gid) is not None:
            continue
        # Hardware-frame graphs (e.g. scale_vt) need a live hw_frames_ctx, not a software buffer.
        if g.get("hw_device") or any(
            n.get("kind") == "decode" and n.get("input") in hw_inputs for n in g.get("nodes", [])
        ):
            continue
        if "raw" in g:
            spec = g["raw"]
        else:
            spec = rt.per_stream_string(graphs, gid) or rt.complex_graph_string(g)
        if spec:
            specs.append(f"graph={spec}")
    for s in specs:
        if s not in seen:
            seen.add(s)
            unique.append(s)
    return unique


def probe_batch(specs: list, timeout: int = 120) -> tuple[list, str, float]:
    """One probe process answers every check: libav's registration costs ~90 ms."""
    import time

    t0 = time.perf_counter()
    p = subprocess.run(
        [str(PROBE), "--check-batch"],
        input="\n".join(specs),
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    ms = round((time.perf_counter() - t0) * 1000, 2)
    per: dict = {}
    for line in p.stdout.splitlines():
        idx, _, rest = line.partition(" ")
        spec_idx, _, body = rest.partition(" ")
        if idx != "check" or not spec_idx.isdigit():
            continue  # `verdict N …` and `done …` are the probe's own tallies
        per.setdefault(int(spec_idx), []).append(body)
    checks = [
        (body.split(" ")[1], body.split(" ", 2)[2] if body.startswith("fail ") else "ok")
        for lines in per.values()
        for body in lines
    ]
    detail = ""
    if p.returncode:
        detail = (p.stderr or "").strip().splitlines()[-1] if p.stderr.strip() else ""
    return checks, detail, ms


def preflight(ir: dict) -> Verdict:
    """Every check the build can answer for this pipeline, in one Verdict."""
    if not PROBE.exists():
        raise SystemExit(f"{PROBE} is missing: run tools/build_probe.sh")
    checks, detail, ms = probe_batch(checks_for(ir))
    return Verdict(ok=not any(r != "ok" for _, r in checks), checks=checks, detail=detail, ms=ms)
