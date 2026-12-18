# The Pipeline IR

[`ir.schema.json`](ir.schema.json) defines the pipeline intermediate representation (JSON Schema draft 2020-12). Every pipeline in `ffmpeg-sdk` — whether parsed from an existing `ffmpeg` command line, authored directly as JSON, or emitted by a future high-level helper — takes this shape.

The 1.1.0 application form has an ordered `application` array and no file inputs or outputs.
The first entry is a named `source`. Each subsequent `transform` or `sink` references an earlier
producer by name in `from`. Names are unique and every producer must lead to a sink.
Only the host supplies executable bindings. See [application pipelines](../docs/video.md#application-pipelines).

The 1.0.0 FFmpeg form has three top-level stages **inputs → graphs → outputs**, plus global and progress settings.

```
global     threads · log_level · timestamps · hw_devices · auto_conversion_filters · options
inputs[]   id · url · format · seek · loops · hwaccel · read_rate · decoders · options · written
graphs[]   id · nodes[] (decode | filter | convert | label | raw_filter) · links[] · resources · spelling
outputs[]  id · url · format · on_exists · mappings[] · streams[] · metadata · attachments · options · written
             streams[]: media · source · codec · codec_spelling · rc · bitstream_filters ·
                        disposition · display_matrix · timestamps · frames · options · written
progress   enabled · url · fields · period · cancel · receipt
raw_argv   pre[] · post[]
```

---

## Why the IR uses these shapes

| IR concept | Why it is modeled this way |
| --- | --- |
| `seek.mode` | In `ffmpeg`, `-ss` before `-i` performs a fast keyframe seek, while `-ss` after `-i` decodes and discards frames. Storing a single timestamp plus an implicit ordering convention reproduces that footgun. Making `seek.mode` explicit separates the two behaviors. |
| `convert` nodes | Pixel-format and sample-format conversions directly affect quality, color accuracy, and performance. Implicit `swscale` insertion is invisible in command diffs. Modeling `convert` as an explicit graph node — and letting `global.auto_conversion_filters: false` reject implicit conversions at validation time — makes format changes visible and reviewable. |
| `options` maps | Every codec, filter, muxer, demuxer, and bitstream filter exposes its own `AVOption` table. Keeping them in `options` dictionaries keyed by `ffmpeg`'s own option names lets the generated build surface type-check them without hand-coding thousands of schema fields that break across releases. |
| `written` option lists | Semantic maps (`rc`, `options`, `force_key_frames`) exist for validation. To prevent the compiler from silently renaming or dropping flags the caller supplied (for example, turning bare `-crf 23` into `-crf:v 23`), `input`, `output`, and `outputStream` also record `written` `{token, value}` pairs so the CLI compiler prints what the caller actually wrote. |
| Typed `mappings` | Structured selectors (such as `{kind: "media", file: "in0", media: "audio", index: 3}`) can be checked against probed input streams, avoiding brittle regexes over `-map` strings. |
| Closed `rc` (rate control) | `-crf`, `-qp`, `-b:v`, `-maxrate`, and `-bufsize` interact in codec-specific ways; `ffmpeg` often accepts contradictory combinations silently. Grouping them under `rc.mode` makes validity checkable, while `rc.spelling` preserves codec-specific spellings (`-crf` vs `-cq`). |
| `on_exists` defaults to `fail` | Unlike `-y` (which is global in the CLI), `on_exists` is per-output and refuses to overwrite existing files unless explicitly allowed. |
| Typed escape hatches (`raw_filter`, `raw_argv`) | Unmodeled filter fragments and raw CLI tokens remain typed IR nodes instead of opaque strings, so they still serialize, participate in schema validation, and appear in run receipts. |

---

## Compilation rules: IR → `ffmpeg` argv

In `ffmpeg`, option position matters: options attach to the *next* input or output file. The CLI compiler (`tools/ir_roundtrip.py:emit`) emits global flags first, then each input's options followed by `-i <url>`, then filter graphs, then each output's options followed by `<url>`.

| IR field | Emitted `ffmpeg` argv |
| --- | --- |
| `global.threads` | `-threads N` (global, at the front of argv) |
| `inputs[i].seek` (`mode: "input"`) | `-ss <at>` immediately before that input's `-i` |
| `inputs[i].seek` (`mode: "output"`) | `-ss <at>` in the output block (with `-accurate_seek` when required) |
| `inputs[i].format`, `.decoders`, `.options` | `-f <fmt>`, `-c:<media> <decoder>`, and input options before `-i` |
| `inputs[i].hwaccel` | `-hwaccel`, `-hwaccel_device`, `-hwaccel_output_format` |
| `graphs[g]` (per-stream linear or labelled chain) | `-vf <chain>` or `-af <chain>` on the owning output stream, preserving argument order and aliases via `spelling` |
| `graphs[g]` (multi-input / complex graph) | `-filter_complex <graph>` in topological order, preserving written chain layout and pad labels via `spelling` |
| `graphs[g].raw` | `-filter_complex <raw>` verbatim, with `raw_exports` declaring exported pad names |
| `graphs[g].nodes[kind=convert]` | The corresponding `format`, `scale`, `aformat`, or `aresample` filter |
| `outputs[o].mappings[]` & pad-bound `streams[]` | `-map <selector>` and `-map [<pad>]`, emitted in written order using `map_index` |
| `outputs[o].streams[].codec` | `-c:<media> <codec>` (or `codec_spelling`, e.g. `-vcodec`), `copy` verbatim |
| `outputs[o].streams[].written` | Exact `{token, value}` pairs as written (used instead of re-deriving `rc`, `options`, `frames`, `force_key_frames`, `disposition`, and two-pass flags) |
| `outputs[o].streams[].rc` / `.options` (when `written` is absent) | Canonical `-crf` / `-qp` / `-b:` / `-maxrate:` / `-bufsize:` and sorted `-<name>:<media> <value>` |
| `outputs[o].streams[].bitstream_filters` | `-bsf:<media> f1,f2=k=v` |
| `outputs[o].media_policies` | `-vn`, `-an`, `-sn`, `-dn` |
| `outputs[o].on_exists` | `-y` for `overwrite`, `-n` or omitted for `fail` |
| `progress` | `-nostats -progress <url>` (defaults to `pipe:2`; `runtime/run.py` routes to `pipe:1` during managed execution) |

**Determinism:** When compiling freshly constructed IR (without `written`), options inside each block are sorted by key so equivalent IR documents emit identical argv. When round-tripping parsed CLI commands, `written` preserves the caller's exact option tokens and order.

---

## Compilation rules: IR → `libav*` (planned P2 backend)

The planned in-process backend compiles the same IR directly to `libav*` calls inside an isolated worker subprocess (so a codec crash cannot take down the host process):

| IR field | `libav*` equivalent |
| --- | --- |
| `inputs[i]` | `avformat_open_input` + `avformat_find_stream_info` with options passed in an `AVDictionary` |
| `graphs[g].nodes[kind=decode]` | Matching decoder feeding an `AVFilter` `buffersrc` |
| `graphs[g].nodes[kind=filter]` | `avfilter_graph_create_filter` + `av_set_options_string` |
| `graphs[g].nodes[kind=convert]` | The equivalent filter, or `sws_getCachedContext` / `swr_alloc_set_opts2` for in-memory frames |
| `graphs[g].nodes[kind=label]` | Pad attached to a `buffersink` |
| `outputs[o].streams[]` | `avformat_new_stream` + `avcodec_open2` + `avcodec_send_frame` / `avcodec_receive_packet` + `av_interleaved_write_frame` |
| `global.hw_devices` | `av_hwdevice_ctx_create`, attached to decoder and encoder `hw_device_ctx` |
| `progress` | Muxer and codec stats callbacks emitting the same typed events as the CLI `-progress` parser |
| `cli-only` features (e.g. two-pass, display matrix, overwrite check) | Emulated in the runner according to [`LEDGER.md`](../LEDGER.md) |

**Escape-hatch precedence:** `raw_argv.pre/post`, `inputs[].raw`, `outputs[].raw`, and `streams[].raw` are appended in declaration order after the structured fields they accompany. A raw entry that duplicates an option already emitted by the IR is a validation error rather than a silent last-wins override.

---

## Compiler and validator invariants

1. **Unique IDs and valid links:** Every input, output, graph, and node `id` is unique, and all links resolve to declared nodes (`tools/validate_ir.py` checks these beyond JSON Schema).
2. **Exported pads resolve:** Every stream with `source: {graph, pad}` references a pad that the named graph actually exports.
3. **Media types match across links:** Linking a video pad into an audio pad is caught statically, before execution.
4. **Build compatibility is checked up front:** `tools/validate_surface.py` checks codec/filter existence, option names, enum values, and numeric ranges against the probed surface; `runtime/preflight.py` asks `libav*` whether the muxer, encoder, container/codec pair, pixel format, and filter graph can actually configure.
5. **Consistent time units:** Public APIs use seconds; `time_base` overrides are explicit under `timestamps`. Nothing outside the runtime deals with `AV_TIME_BASE`.
6. **Raw nodes are CLI-only:** Any IR containing a raw node (`raw_filter`, `raw_argv`, or `.raw`) targets the CLI backend; the in-process backend must reject it at validation time with `EscapeHatchUnsupported`.
7. **Deterministic output:** Compiling the same IR always produces the same argv bytes.

---

## Typing `options` via the generated surface

In `ir.schema.json`, `options` maps accept arbitrary JSON scalars because valid option keys and types depend on the installed `ffmpeg` build. `tools/make_surface.py` probes `libav*` directly (`tools/av_probe.c`) to generate per-object option tables under `build/surface-index/`, and `tools/validate_surface.py` validates every `options` map against those tables:

- `libx264` option names are checked against the encoder's own table and child classes (with close-match suggestions for typos like `aqmode` → `aq-mode`).
- Enum values are checked against attached `AV_OPT_TYPE_CONST` members (for int and flags options).
- Numeric values are checked against the `min` and `max` bounds stored in `AVOption` structs.
- Every generated surface carries the build's `config_hash` and `census_fingerprint` so build mismatches are detectable.
