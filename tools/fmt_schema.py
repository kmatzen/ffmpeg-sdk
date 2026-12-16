#!/usr/bin/env python3
"""Reformat ir/ir.schema.json in the hand-edited style: one property per line,
leaf objects kept on one line.

The schema is the artifact people review, so its diff has to read as the fields
it adds. json.dumps(indent=2) explodes every leaf; a generator that patches it
in place then leaves a 1700-line diff. Formatting is a property of the file, so
it lives here and the gate can check it: `--check` fails when the file drifts.

    python3 tools/fmt_schema.py [--check] [path ...]
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LEAF_OK = (str, int, float, bool, type(None))


def dump(value, indent: int) -> list[str]:
    pad = "  " * indent
    inner = "  " * (indent + 1)
    if isinstance(value, dict):
        if not value:
            return ["{}"]
        items = []
        for k, v in value.items():
            rendered = dump(v, indent + 1)
            items.append(f"{inner}{json.dumps(k)}: {rendered[0]}")
            items.extend(rendered[1:])
        return [f"{pad}{{"] + items + [f"{pad}}}"]
    if isinstance(value, list):
        if not value:
            return ["[]"]
        if all(isinstance(v, LEAF_OK) for v in value):
            return [f"{pad}{json.dumps(value)}"]
        out = [
            f"{pad}[",
        ]
        for v in value:
            rendered = dump(v, indent + 1)
            out.extend(rendered)
        out.append(f"{pad}]")
        return out
    return [f"{pad}{json.dumps(value)}"]


def render(value) -> str:
    """Like dump(), but a dict whose values are all leaves stays on one line."""

    def emit(v, ind):
        pad = "  " * ind
        if isinstance(v, dict):
            if not v:
                return "{}"
            if all(isinstance(x, LEAF_OK) for x in v.values()):
                return (
                    "{ " + ", ".join(f"{json.dumps(k)}: {emit(x, 0)}" for k, x in v.items()) + " }"
                )
            body = ",\n".join(
                f"{'  ' * (ind + 1)}{json.dumps(k)}: {emit(x, ind + 1)}" for k, x in v.items()
            )
            return f"{{\n{body}\n{pad}}}"
        if isinstance(v, list):
            if not v:
                return "[]"
            if all(isinstance(x, LEAF_OK) for x in v):
                return json.dumps(v)
            body = ",\n".join(f"{'  ' * (ind + 1)}{emit(x, ind + 1)}" for x in v)
            return f"[\n{body}\n{pad}]"
        return json.dumps(v)

    return emit(value, 0) + "\n"


def main(argv: list[str]) -> int:
    check = "--check" in argv
    paths = [Path(a) for a in argv if not a.startswith("--")] or [ROOT / "ir" / "ir.schema.json"]
    rc = 0
    for path in paths:
        current = path.read_text()
        want = render(json.loads(current))
        json.loads(want)  # the formatter must not change the document
        if json.loads(want) != json.loads(current):
            print(f"DEFORMATTED {path}: formatting changed the document")
            return 2
        if check:
            if current == want:
                print(f"formatted {path.name}")
            else:
                print(f"DRIFT {path.name}: run tools/fmt_schema.py")
                rc = 1
        else:
            path.write_text(want)
            print(f"wrote {path.name}")
    return rc


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
