#!/usr/bin/env python3
"""G10: pre-flight answers before the encode, and names what it rejected. SPEC §5.

Two directions are proved. The IR examples must all pass, so a pre-flight is not a gate
that blocks real work. And a pipeline this build cannot run must be refused here, in
milliseconds, with the rejected component named: that is the difference between a failure
at 2 s and one at 2 h.

The refusals are shape questions only — muxer, encoder, container/codec, pixel format,
filter graph. Value ranges and enum spellings are `tools/validate_surface.py`'s.
"""

from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "runtime"))
sys.path.insert(0, str(ROOT))

import preflight  # noqa: E402

EXAMPLES = ROOT / "ir" / "examples"

# A pipeline this build cannot run, and the component the verdict must name. `stream`
# patches go on every stream of the output, `output` patches on the output itself.
REFUSALS = [
    {
        "label": "encoder missing from the build",
        "stream": {"codec": "no_such_encoder_xyz"},
        "want": "codec",
    },
    {
        "label": "muxer missing from the build",
        "output": {"format": "no_such_muxer_xyz"},
        "want": "format",
    },
    {
        "label": "codec the container cannot carry",
        "stream": {"codec": "rawvideo"},
        "want": "container",
    },
    {
        "label": "encoder cannot produce that pixel format",
        "stream": {"codec": "libx264", "pix_fmt": "rgb24"},
        "want": "pix_fmt",
    },
    {
        "label": "filter that does not exist",
        "stream": {"filter_string": "nosuchfilter=1"},
        "want": "filter",
    },
]


def ir_for(path: Path) -> dict:
    return json.loads(path.read_text())


def main() -> int:
    rows = [
        ("example", p.stem.removesuffix(".ir"), preflight.preflight(ir_for(p)))
        for p in sorted(EXAMPLES.glob("*.ir.json"))
    ]
    for case in REFUSALS:
        ir = copy.deepcopy(ir_for(EXAMPLES / "transcode.ir.json"))
        ir["outputs"][0].update(case.get("output", {}))
        for st in ir["outputs"][0]["streams"]:
            st.update(case.get("stream", {}))
        rows.append(("refusal", case["label"], preflight.preflight(ir)))

    for kind, label, v in rows:
        why = ""
        if not v.ok:
            reason = next((r for c, r in v.checks if c == v.component and r != "ok"), v.detail)
            why = f"{v.component} — {reason}"
        print(f"{kind:8} {'ok  ' if v.ok else 'FAIL'} {label:38} {why:62} {v.ms:.0f} ms")

    bad_examples = [n for k, n, v in rows if k == "example" and not v.ok]
    want = {c["label"]: c["want"] for c in REFUSALS}
    accepted = [n for k, n, v in rows if k == "refusal" and v.ok]
    named_wrong = [
        (n, v.component, want[n])
        for k, n, v in rows
        if k == "refusal" and not v.ok and v.component != want[n]
    ]
    anonymous = [n for k, n, v in rows if k == "refusal" and not v.ok and not v.checks]

    for name in bad_examples:
        print(f"a real IR example failed pre-flight: {name}")
    for name in accepted:
        print(f"the build accepted a pipeline this gate expects it to refuse: {name}")
    for name, got, expected in named_wrong:
        print(f"naming: {name} named {got!r}, expected {expected!r}")
    for name in anonymous:
        print(f"refusal with no named component: {name}")

    slowest = max(v.ms for _, _, v in rows)
    refused = sum(1 for _, _, v in rows if not v.ok)
    verdict = not (bad_examples or accepted or named_wrong or anonymous)
    print(
        f"pre-flight: {refused} refused, {len(rows) - refused} accepted, slowest {slowest:.0f} ms"
    )
    print("pre-flight: " + ("GREEN" if verdict else "RED"))
    return 0 if verdict else 1


if __name__ == "__main__":
    sys.exit(main())
