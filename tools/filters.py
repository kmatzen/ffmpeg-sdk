#!/usr/bin/env python3
"""ffmpeg's filtergraph grammar, typed by the generated surface. SPEC.md §5, GAPS.md.

`-vf scale=1280:720` is 12 of the corpus's 17 round-trip gaps, and it is the reason the
IR claims to model graphs. Hand-writing 481 filters' argument tables is the ceiling this
project refuses, so this module reads the tables the pinned build publishes:
`build/surface-index/filter__<name>.json`, one shard per filter, generated from libavfilter
by `tools/av_probe.c`.

What that buys, and the two facts the grammar depends on:

* **Named arguments** resolve through the shard, including aliases: `-vf scale=width=640`
  names `width`, which is the same AVOption as `w`. A key no such filter declares is a
  `FilterGap` — the typo class the P1 exit test measures.
* **Positional arguments** bind by `offset`, ffmpeg's own numbering key: options sharing
  an offset are aliases and share one slot, so `scale=640:-2` is `w` and `h`, not `w` and
  `width`. `tools/check_positional.py` proves that reading against the build.

Quoting follows ffmpeg: `'...'` protects `:` `,` `;` `[` `]`, and a backslash escapes one
character. A value carrying a single quote, a labelled pad, or a `;` chain is left to the
caller as a raw fragment: this module refuses to guess, and the gate counts what it
refused.
"""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INDEX = ROOT / "build" / "surface-index"

SPECIAL = set(":,;=[]'\\")
NUMERIC = ("int", "integer", "float", "double", "rational", "q52", "duration")
BOOLS = {
    "1": True,
    "0": False,
    "true": True,
    "false": False,
    "yes": True,
    "no": False,
    "t": True,
    "f": False,
    "y": True,
    "n": False,
}


class FilterGap(Exception):
    """This string cannot be typed by the surface: the caller keeps it raw."""


def require_index() -> None:
    """Say what to run, in words, when the surface index is not there yet.

    The index lives under `build/` because it is a property of the ffmpeg binary on this
    box, so a fresh clone of the standalone repository has none, and every typed reader
    would otherwise die with a bare `FileNotFoundError` naming a shard.
    """
    if not (INDEX / "_names.json").exists():
        raise SystemExit(
            f"{INDEX / '_names.json'} is missing. The surface index is a build artifact, "
            "not a committed file: run tools/make_surface.py (tools/check.sh runs it) to "
            "generate it from the libav* tables of the ffmpeg on this PATH."
        )


_NAMES: dict | None = None


def surface_has(entity: str) -> bool:
    """Is `entity` in the build the surface came from? Bare (`drawtext`) asks every
    kind; qualified (`encoder:libx264`) asks one. A corpus command that names a filter
    this build was compiled without is a portability note, not a parser gap."""
    global _NAMES
    if _NAMES is None:
        import json

        require_index()
        with (INDEX / "_names.json").open() as fh:
            _NAMES = json.load(fh)
    kind, sep, name = entity.partition(":")
    if sep:
        return name in _NAMES.get(kind, [])
    return any(name in v for v in _NAMES.values())


def shard(name: str) -> dict:
    require_index()
    path = INDEX / f"filter__{name.replace('/', '_')}.json"
    if not path.exists():
        raise FilterGap(f"filter {name!r} is not in this build's surface")
    with path.open() as fh:
        return json.load(fh)


def slots(opts: dict) -> list[tuple[str, dict]]:
    """Positional slots in declaration order: one per distinct offset.

    `scale` declares w and width at the same offset, and ffmpeg gives them one slot; a
    binder that numbers both binds `scale=640:-2` to w and width, and the height is lost.
    """
    seen, out = set(), []
    for name, o in opts.items():
        if o.get("type") in ("const",) or "offset" not in o:
            continue
        key = (o.get("offset"), o.get("type"))
        if key in seen:
            continue
        seen.add(key)
        out.append((name, o))
    return out


def canon(opts: dict, key: str) -> str:
    """An option name as the surface spells it: aliases share an offset with their alias."""
    if key not in opts:
        raise FilterGap(f"filter has no option {key!r}")
    want = opts[key]
    for name, o in opts.items():
        if o.get("offset") == want.get("offset") and o.get("type") == want.get("type"):
            return name
    return key


def typed(o: dict, value: str):
    t = o.get("type")
    # An option with a const list takes its names: `fade=t=in` is ffmpeg's spelling of
    # the same value as `t=0`, and the name is what a person reads and the gate compares.
    names = {v.get("name") for v in o.get("values", [])}
    if value in names:
        return value
    if t == "duration":
        try:
            return float(value) if "." in value else int(value)
        except ValueError:
            return value
    if t == "bool":
        v = BOOLS.get(value.strip().lower())
        if v is None:
            raise FilterGap(f"{value!r} is not a boolean")
        return v
    if t in ("int", "integer"):
        try:
            return int(value)
        except ValueError:
            raise FilterGap(f"{value!r} is not an integer") from None
    if t in ("float", "double"):
        try:
            return float(value)
        except ValueError:
            raise FilterGap(f"{value!r} is not a number") from None
    return value


def scan(s: str) -> list[str]:
    """Split a filter argument list on ':' outside quotes, keeping each raw arg."""
    args, cur, quote, i = [], "", None, 0
    while i < len(s):
        ch = s[i]
        if quote:
            cur += ch
            if ch == quote:
                quote = None
        elif ch in "'\"":
            quote = ch
            cur += ch
        elif ch == "\\" and i + 1 < len(s):
            cur += ch + s[i + 1]
            i += 2
            continue
        elif ch == ":":
            args.append(cur)
            cur = ""
        else:
            cur += ch
        i += 1
    args.append(cur)
    return args


def unquote(v: str) -> str:
    out, quote, i = [], None, 0
    while i < len(v):
        ch = v[i]
        if quote:
            if ch == quote:
                quote = None
            elif ch == "'":
                raise FilterGap("a quoted value carrying a quote is not parsed here")
            else:
                out.append(ch)
        elif ch in "'\"":
            quote = ch
        elif ch == "\\" and i + 1 < len(v):
            out.append(v[i + 1])
            i += 2
            continue
        else:
            out.append(ch)
        i += 1
    return "".join(out)


def quote(v) -> str:
    if v is True:
        s = "true"
    elif v is False:
        s = "false"
    elif isinstance(v, float) and v.is_integer():
        # The IR holds -16.0 for loudnorm's I; ffmpeg was told -16, and an SDK that
        # rewrites the value on the way out cannot claim a faithful argv.
        s = str(int(v))
    else:
        s = str(v)
    if any(c in SPECIAL for c in s):
        if "'" in s:
            raise FilterGap(f"value {s!r} needs quoting and carries a quote")
        return f"'{s}'"
    return s


def bind(name: str, argstring: str) -> tuple[dict, list[str], dict]:
    """One filter's arguments -> (options by canonical name, positional order, aliases).

    `aliases` records the spelling the person wrote when it is not the canonical name,
    the same trick rate control plays with `rc.spelling`: `-vf fade=t=in` and
    `fade=type=in` are the same AVOption in two spellings, and a compiler that answers
    with the other one cannot show the caller the argv it was given.
    """
    opts = shard(name).get("options", {})
    if not opts and argstring.strip():
        raise FilterGap(f"filter {name!r} takes no options in this build")
    positional, options, aliases = [], {}, {}
    order = slots(opts)
    next_slot = 0
    for raw in scan(argstring) if argstring.strip() else []:
        key, sep, rest = raw.partition("=")
        if sep and key.strip().isidentifier():
            wrote = key.strip()
            cname = canon(opts, wrote)
            options[cname] = typed(opts[wrote], unquote(rest))
            if cname != wrote:
                aliases[cname] = wrote
            continue
        if next_slot >= len(order):
            raise FilterGap(f"filter {name!r} has no positional slot {next_slot + 1}")
        cname, cdef = order[next_slot]
        next_slot += 1
        options[cname] = typed(cdef, unquote(raw))
        positional.append(cname)
    return options, positional, aliases


class Parsed:
    def __init__(self, name: str, options: dict, positional: list[str], aliases: dict):
        self.name, self.options = name, options
        self.positional, self.aliases = positional, aliases


def parse_chain(spec: str) -> list[Parsed]:
    """A labelled-free filter chain: `fps=10,scale=640:360` -> [Parsed, Parsed]."""
    if "[" in spec or "]" in spec:
        raise FilterGap("labelled pads need graph resolution (P0c-2)")
    if ";" in spec:
        raise FilterGap("a multi-chain graph needs graph resolution (P0c-2)")
    out = []
    for item in split_chain(spec):
        name, sep, argstring = item.partition("=")
        name = name.strip()
        if not name.replace("_", "").isalnum():
            raise FilterGap(f"{item!r} is not a filter")
        options, positional, aliases = bind(name, argstring if sep else "")
        out.append(Parsed(name, options, positional, aliases))
    if not out:
        raise FilterGap("empty filter chain")
    return out


def split_chain(spec: str) -> list[str]:
    parts, cur, quote, i = [], "", None, 0
    while i < len(spec):
        ch = spec[i]
        if quote:
            cur += ch
            if ch == quote:
                quote = None
        elif ch in "'\"":
            quote = ch
            cur += ch
        elif ch == "\\" and i + 1 < len(spec):
            cur += ch + spec[i + 1]
            i += 2
            continue
        elif ch == ",":
            parts.append(cur)
            cur = ""
        else:
            cur += ch
        i += 1
    parts.append(cur)
    return [p for p in (x.strip() for x in parts) if p]


def chain_string(pairs: list[tuple]) -> str:
    """The filter string for [(name, options, positional, aliases)], positional first."""
    items = []
    for name, options, positional, aliases in pairs:
        args = []
        rest = dict(options)
        for key in positional:
            args.append(quote(rest.pop(key)))
        for key, value in rest.items():
            args.append(f"{aliases.get(key, key)}={quote(value)}")
        items.append(name + ("=" + ":".join(args) if args else ""))
    return ",".join(items)


# A filtergraph is chains, and pads are the only thing chains exchange.
# Both become IR: the first is a link, the second a decode node. The written text is kept
# on the link, because `[0:v]` and a generated label name the same pad and only one of
# them is what the person typed.


def split_on(spec: str, ch: str) -> list[str]:
    """Split on `ch` at top level: quotes and backslash escapes hide it."""
    parts, cur, quote, i = [], "", None, 0
    while i < len(spec):
        c = spec[i]
        if quote:
            cur += c
            if c == quote:
                quote = None
        elif c in "'\"":
            quote = c
            cur += c
        elif c == "\\" and i + 1 < len(spec):
            cur += c + spec[i + 1]
            i += 2
            continue
        elif c == ch:
            parts.append(cur)
            cur = ""
        else:
            cur += c
        i += 1
    parts.append(cur)
    return parts


def _pads(text: str, at: int) -> tuple[list[str], int]:
    """Consume `[label]` specs from `at`; returns (labels, index of the first non-pad)."""
    labels = []
    while at < len(text) and text[at] == "[":
        end = text.find("]", at)
        if end < 0:
            raise FilterGap(f"`{text[at : at + 20]}` opens a pad with `[` and never closes it")
        labels.append(text[at + 1 : end])
        at = end + 1
        while at < len(text) and text[at] == " ":
            at += 1
    return labels, at


class Chain:
    def __init__(self, inputs: list[str], filters: list[Parsed], outputs: list[str]):
        self.inputs, self.filters, self.outputs = inputs, filters, outputs


def parse_graph(spec: str) -> list[Chain]:
    """A `-filter_complex` string -> typed chains, with pads as written.

    Raises FilterGap when the generated surface does not know a filter or an option, so
    the caller keeps the string raw and says why, instead of compiling a graph the build
    would reject at encode time.
    """
    if len(spec) > 1 and spec[0] == "'" and spec[-1] == "'":
        spec = unquote(spec[1:-1])
    chains = []
    for raw in split_on(spec, ";"):
        raw = raw.strip()
        if not raw:
            raise FilterGap("an empty chain in a filtergraph (`;;`, or a trailing `;`)")
        inputs, at = _pads(raw, 0)
        body = raw[at:].strip()
        if not body:
            raise FilterGap(f"chain `{raw}` names pads but no filter")
        parts = split_chain(body)
        labels: list[str] = []
        opener = [i for i, c in enumerate(parts[-1]) if c == "["]
        if opener:
            i = opener[0]
            tail = parts[-1][i:]
            if any(c in "'\"" for c in parts[-1][:i][-1:]):
                raise FilterGap(f"a pad label next to a quoted value in `{raw}`")
            labels, end = _pads(tail, 0)
            if tail[end:].strip():
                raise FilterGap(f"text after an output label in `{raw}`")
            head = parts[-1][:i].rstrip()
            if head.endswith((":", "=")):
                raise FilterGap(f"chain `{raw}` ends mid-option")
            parts = parts[:-1] + ([head] if head else [])
        parsed = []
        for seg in parts:
            name, sep, argstring = seg.partition("=")
            name = name.strip()
            if not name.replace("_", "").isalnum():
                raise FilterGap(f"{seg!r} is not a filter")
            options, positional, aliases = bind(name, argstring if sep else "")
            parsed.append(Parsed(name, options, positional, aliases))
        if not parsed:
            raise FilterGap(f"chain `{raw}` has no filter")
        chains.append(Chain(inputs, parsed, labels))
    if not chains:
        raise FilterGap("empty filtergraph")
    return chains
