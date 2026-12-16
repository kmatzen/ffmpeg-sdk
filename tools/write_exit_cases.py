#!/usr/bin/env python3
"""Write the P1 exit cases: SPEC.md §10 (P1) "the exit test".

Each case is a schema-valid IR pipeline with exactly one defect that only the generated
surface can see, plus the reason the validator must give. The test asserts the reason,
so a rejection for an unrelated cause does not pass.

    python3 tools/write_exit_cases.py
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STREAM_BASE = ROOT / "ir" / "examples" / "transcode.ir.json"
GRAPH_BASE = ROOT / "ir" / "examples" / "watermark-graph.ir.json"
# Schema-invalid cases live in examples/invalid; these are schema-VALID and
# exist to be refused by the generated surface, so they keep their own shelf.
OUT = ROOT / "ir" / "examples" / "invalid-surface"


def first_stream(doc: dict) -> dict:
    for out in doc["outputs"]:
        for st in out.get("streams", []):
            if st.get("codec") and st["codec"] != "copy":
                return st
    raise SystemExit("base example has no encoded stream")


def first_filter(doc: dict) -> dict:
    for g in doc.get("graphs", []):
        for n in g["nodes"]:
            if n.get("kind") == "filter":
                return n
    raise SystemExit("base example has no filter node")


def stream(codec=None, **options):
    def mutate(doc):
        st = first_stream(doc)
        if codec:
            st["codec"] = codec
        st.setdefault("options", {}).update(options)
        return doc

    return mutate


def filt(name, **options):
    def mutate(doc):
        n = first_filter(doc)
        n["filter"] = name
        n["options"] = options
        return doc

    return mutate


CASES = [
    ("unknown-encoder", STREAM_BASE, "no encoder named 'libx2644'", stream(codec="libx2644")),
    ("unknown-option", STREAM_BASE, "'libx264' has no option 'aqmode'", stream(aqmode=1)),
    (
        "bad-enum-value",
        GRAPH_BASE,
        "'repeatd' is not one of",
        filt("overlay", eof_action="repeatd"),
    ),
    # trellis is an int with no const set, so the only thing that can be wrong is a
    # value outside the declared range — the shape of a fat-fingered `-trellis`.
    ("out-of-range", STREAM_BASE, "is outside the int range", stream(trellis=9999999999)),
    ("unknown-filter", GRAPH_BASE, "no filter named 'scal'", filt("scal", w=1920, h=1080)),
]


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    written, manifest = [], {}
    for name, base, reason, mutate in CASES:
        doc = mutate(copy.deepcopy(json.loads(Path(base).read_text())))
        doc["_exit_case"] = {"defect": name, "reason": reason}
        path = OUT / f"surface-{name}.ir.json"
        path.write_text(json.dumps(doc, indent=2) + "\n")
        written.append(path.name)
        manifest[name] = {"reason": reason, "base": Path(base).name}
    (OUT / "surface-exit-cases.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print(f"wrote {len(written)} exit cases: {', '.join(written)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
