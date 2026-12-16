"""Name what ffmpeg actually rejected, and where in the IR to fix it: SPEC.md §10 (P1).

ffmpeg's diagnostics are one line of prose plus a context prefix, and the wording belongs
to the build. Every rule here is fitted to a captured fixture in `runtime/fixtures/`
(tools/capture_runtime.py), and a gate fails if a captured failure stops classifying, so
an upgrade that rewords a message is a finding rather than a silent generic error.

The token is the part a person acts on. ffmpeg quotes it in most messages; where it does
not (a missing encoder is reported as "Encoder not found" with no name), the token comes
from the argv the run was given, which the SDK holds.
"""

from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass
class Finding:
    cls: str
    token: str | None
    message: str
    ir_path: str
    hint: str

    def __str__(self) -> str:
        where = f" (fix {self.ir_path})" if self.ir_path else ""
        tok = f": {self.token}" if self.token else ""
        return f"{self.cls}{tok}{where} — {self.hint}"


# (class, pattern, token group, ir_path, hint). Group 0 means "no quoted token".
RULES: list[tuple[str, str, int, str, str]] = [
    (
        "unknown_option",
        r"Unrecognized option '([^']+)'\.",
        1,
        "raw_argv.pre",
        "this option does not exist in the pinned build",
    ),
    (
        "unknown_filter",
        r"Error parsing filterchain '([^']*)'",
        1,
        "graphs[].nodes[].filter",
        "a filter in this chain is not in the build",
    ),
    (
        "unknown_label",
        r"Output with label '([^']+)' does not exist",
        1,
        "graphs[].nodes[].label, outputs[].streams[].source.label",
        "nothing exports this label",
    ),
    (
        "unknown_pixel_format",
        r"Unknown pixel format requested: ([^.\s]+)",
        1,
        "outputs[].streams[].pix_fmt",
        "not a pixel format this build knows",
    ),
    (
        "bad_value",
        r"Invalid duration for option (\w+): (\S+)",
        2,
        "inputs[].seek.at, outputs[].seek",
        "not a duration",
    ),
    (
        "no_matching_stream",
        r"Failed to set value '([^']*)' for option 'map'",
        1,
        "outputs[].streams[].source.select",
        "this map matches no stream in the inputs",
    ),
    (
        "bad_option_value",
        r"Failed to set value '([^']*)' for option '([^']*)'",
        1,
        "options",
        "the option rejected this value",
    ),
    (
        "missing_input",
        r"Error opening input file (\S+)\.",
        1,
        "inputs[].url",
        "the input cannot be opened",
    ),
    # Measured text: "Could not find tag for codec rawvideo in stream #0, codec not
    # currently supported in container".
    (
        "codec_incompatible",
        r"Could not find tag for codec (\w+) in (?:stream )?#\d",
        1,
        "outputs[].streams[].codec, outputs[].format",
        "this container cannot carry this codec",
    ),
    (
        "unknown_filter",
        r"No such filter: '([^']+)'",
        1,
        "graphs[].nodes[].filter",
        "this build was compiled without that filter",
    ),
    (
        "unknown_encoder",
        r"Error opening output files: Encoder not found",
        0,
        "outputs[].streams[].codec",
        "no encoder of this name exists in the build",
    ),
]

COMPILED = [(cls, re.compile(pat), grp, path, hint) for cls, pat, grp, path, hint in RULES]
CODEC_FLAGS = ("-c", "-c:v", "-c:a", "-c:d", "-c:s", "-codec", "-codec:v", "-codec:a")


@dataclass
class Report:
    findings: list[Finding]
    argv: list[str]

    @property
    def primary(self) -> Finding:
        return self.findings[0]

    def classes(self) -> list[str]:
        return [f.cls for f in self.findings]

    def __str__(self) -> str:
        return "\n".join(f"  {f}" for f in self.findings)


def _argv_value(argv: list[str], flags: tuple[str, ...]) -> str | None:
    for i, a in enumerate(argv):
        if a in flags and i + 1 < len(argv):
            return argv[i + 1]
    return None


def _message_at(text: str, at: int) -> str:
    start = text.rfind("\n", 0, at) + 1
    end = text.find("\n", at)
    line = text[start : end if end != -1 else len(text)]
    return re.sub(r"^\[[^\]]+\] ", "", line).strip()


def classify(stderr: str, argv: list[str] | None = None) -> Report:
    """Every rule that fires, most specific first, then the generic catch-all."""
    argv = argv or []
    findings: list[Finding] = []
    seen: set[str] = set()
    for cls, pat, grp, path, hint in COMPILED:
        m = pat.search(stderr)
        if not m or cls in seen:
            continue
        seen.add(cls)
        if grp == 0:
            token = _argv_value(argv, CODEC_FLAGS)
        else:
            # ffmpeg quotes an option without its dash; the IR writes flags with one,
            # and a person reads a finding beside the argv they passed.
            token = "-" + m.group(grp) if cls == "unknown_option" else m.group(grp)
        findings.append(Finding(cls, token, _message_at(stderr, m.start()), path, hint))
    if not findings:
        tail = [ln for ln in stderr.splitlines() if ln.startswith("Error")]
        findings.append(
            Finding(
                "ffmpeg_error",
                None,
                tail[-1] if tail else stderr.strip().splitlines()[-1:],
                "",
                "the build failed with a message this runtime does not classify",
            )
        )
    return Report(findings, argv)
