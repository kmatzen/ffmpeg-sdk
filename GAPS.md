# Round-Trip Gap Queue & Closed Defects

`tools/ir_roundtrip.py` parses every command in `corpus/commands.txtl` into Pipeline IR, validates the IR against `ir/ir.schema.json`, compiles it back to `ffmpeg` argv, and re-parses it. Whenever the parser encounters a feature the IR does not yet fully model (for example, keeping a filter string raw), it records a **gap** rather than failing silently.

You can inspect the live queue at any time:

```bash
uv run --with jsonschema python tools/ir_roundtrip.py | sed -n '/gap queue/,$p'
```

## Current status

On `ffmpeg 9.1` (Homebrew GPL build), **the gap queue is empty**:

- **58 clean** — parse to schema-valid IR, round-trip identically, preserve every written option token, and declare 0 gaps.
- **0 with gaps**, **0 schema rejections**, **0 broken**.
- **5 skipped** (portability facts, not parser gaps) — these commands explicitly declare `build_requires` for entities absent from this Homebrew build (`drawtext`, `subtitles`, `zscale`, `h264_nvenc`, `h264_cuvid`). On a build compiled with FreeType, libass, libzimg, and NVENC, they automatically enter the active round-trip suite.

Output parity across the same 63 commands (`tools/byte_identity.py`): **49 byte-identical**, **9 media-identical** (differing only in non-deterministic container headers such as Matroska SegmentUIDs), **5 skipped**, **0 unexplained** (456 files verified by decoded video/audio frames, 68 by exact bytes).

---

## History of closed round-trip gaps (21 → 0)

| Closed gap | Resolution |
| --- | --- |
| **Ledger-driven option parsing** (`-q:v`, `-q:a`, `-pass`, `-passlogfile`, HLS muxer options, `-force_key_frames`, `-disposition`) | Replaced ad-hoc switch lists with parsing backed by `ledger/ledger.json` and the probed `AVOption` surface (`rc.mode=qscale`, `rc.two_pass`, `outputs[].options`, typed `force_key_frames.at`, `+flag`/`-flag` and numeric `0`/`all` dispositions). |
| **Per-stream filter chains (`-vf`, `-af`)** | `tools/filters.py` parses chains into `decode -> filter* -> label` graph nodes using the probed filter surface, binding positional arguments by `AVOption.offset` (verified by gate G8) and preserving argument spelling. |
| **Complex filtergraphs & `-map` order (`-filter_complex`, `-map`)** | Pad labels link graph nodes directly, `[0:v]` becomes a `decode` node, `-map [pad]` binds streams to exported graph pads, and `map_index` preserves written `-map` stream order ([SPEC.md §10.3](SPEC.md#103-labelled-pads-and--map-order-p0c-2)). |
| **Self-labelled per-stream filter chains** | Recipes like `-vf "split[s0][s1];[s0]palettegen[p];[s1][p]paletteuse"` parse into the same graph representation with implicit endpoints recorded in `spelling.per_stream_labels`, compiling back to identical `-vf` text and byte-identical GIF output. |
| **Codec option aliases (`-vcodec`, `-acodec`)** | Streams record `codec_spelling` so aliases round-trip as written instead of being silently rewritten to `-c:v` / `-c:a`. |
| **Input-side decoders (`-c:v h264` before `-i`)** | Stored in `inputs[].decoders` and emitted before `-i`, verified on corpus commands that force decoders present in this build (`h264`, `aac`). |
| **`-f null -` stdout target** | Treated `-` as a positional filename rather than an unrecognized switch, unblocking null-muxer and pipe analysis commands. |
| **`-progress <url>`** | Recorded in `progress.url` and emitted back verbatim during argv compilation (while `runtime/run.py` may override the sink during managed runs). |

---

## Major gate and compiler defects caught and closed

Beyond the gap queue itself, cross-checking artifacts exposed three classes of defects that are now permanently prevented by automated gates.

### 1. Surface reproducibility bugs (closed by G11)

Diffing regenerated `surface/surface.json` files revealed two nondeterminism bugs:

- **Unreadable rational defaults:** Reading `AVOption.default_val.dbl` for unused rational union members produced process-varying denormal floats (e.g. `2.13512e-314` vs `2.14654e-314`). `tools/av_probe.c` now checks `fpclassify` and omits unreadable defaults instead of emitting garbage.
- **Order-dependent constant joins:** Enum constant attachment previously depended on Python hash/iteration order across CLI help vs `libav*` descriptions. `tools/make_surface.py` now enforces fixed source priority and sorted output.

Gate **G11** (`tools/check_reproducible.py`) regenerates the surface across two processes with different `PYTHONHASHSEED` values and fails on any byte difference.

### 2. Silent option rewriting and a broken media hash (closed in P0f)

An audit of `tools/byte_identity.py` and `tools/ir_roundtrip.py` found three related issues:

| Defect | Why earlier checks missed it | Gate that prevents regression |
| --- | --- | --- |
| **Compiler renamed or dropped options** (bare `-crf 23` became `-crf:v 23`; `-pix_fmt`, `-ar`, `-ch_layout`, `-r`, `-fps_mode`, `-force_key_frames`, `-pass`, and `-passlogfile` were dropped across 10 commands) | Stability checks compare `emit(ir1)` to `emit(ir2)`, so a symmetric drop looks stable; 9 of the 10 still matched on the test fixture's media. | Inputs, outputs, and streams record `written` `{token, value}` pairs so `emit()` prints what the caller wrote. `ir_roundtrip.py` enforces option-token multiset equality across ledger switches ∪ probed AVOptions (`58 of 58`), plus 9 per-option unit tests in `tests/test_gates.py`. |
| **`media_hash` hashed `ffmpeg` error text instead of decoded frames** (`-map` was placed before `-i`, causing `ffmpeg` to print an error quoting the temp directory path) | The function hashed `stdout + stderr` without checking exit status, so it always returned a hash string. | `media_hash` now puts `-map` on the output side, hashes only decoded media, prints certification coverage (`456 decoded, 68 by bytes`), and has a unit test verifying equal hashes across two temp directories. |
| **Seek tests certified empty outputs** (`in.mp4` was 12 s while `seek-both` seeks `-ss 60 -t 10`) | `ffmpeg` exits 0 with a header-only output when seeking past EOF, so both runs matched on an empty file. | Fixtures are now 75 s (covering the deepest seek + duration), and all three seek commands are byte-identical. |

### 3. Runtime fixtures check overwriting its own baseline

`tools/capture_runtime.py --check` previously wrote newly captured fixture files to disk before comparing only exit codes and `len(stderr)`, which silently mutated committed fixtures (`speed=` lines) and could miss same-length wording changes. `--check` now captures strictly in memory, normalizes wall-clock progress fields, and compares scrubbed text line by line.

---

## What comes next

An empty queue over 63 commands proves the parser and compiler cover a wide cross-section of everyday `ffmpeg` usage, not every corner of a 4,800-option tool. The natural next steps are:

1. Growing `corpus/commands.txtl` with harder real-world pipelines and running the suite on a full-feature `ffmpeg` build (with FreeType, libass, libzimg, and hardware codecs) so the 5 currently skipped commands enter active verification.
2. Implementing P2 (in-process `libav*` backend with frame-array I/O) and P3 (high-level convenience verbs compiling to IR).
