# Intercut for Node and browsers

Install the tarball from the GitHub release with `npm install ./kmatzen-intercut-VERSION.tgz`.
Use the default ES module export in Node or map the package name to
`video.mjs` with a browser import map. Serve `video.wasm` next to the module
with MIME type `application/wasm`. When bundling, copy the exported
`@kmatzen/intercut/video.wasm` asset and pass its URL through
`init({ locateFile: () => wasmURL })`.

```js
import init from "@kmatzen/intercut";

const sdk = await init();
const writer = new sdk.VideoWriter("/clip.mkv", 64, 48, 25, 1);
try {
    writer.write(new Uint8Array(64 * 48 * 3));
    writer.close();
} finally {
    writer.delete();
}
const bytes = sdk.FS.readFile("/clip.mkv");
sdk.FS.unlink("/clip.mkv");
sdk.FS.writeFile("/input.mkv", bytes);
const reader = new sdk.VideoReader("/input.mkv");
try {
    const frame = reader.read();
    console.log(frame.width, frame.height, frame.pts, frame.sourceSignal);
} finally {
    reader.delete();
    sdk.FS.unlink("/input.mkv");
}
```

Use one SDK instance per independent in-memory filesystem. Inputs and outputs
must fit in memory. This build reads H.264, HEVC and FFV1 video from MP4
and Matroska and writes RGB24 frames to FFV1 Matroska. No audio or network
protocols are enabled. `read()` returns null at EOF. Each RGB array belongs
to the caller. `seek(index)` uses zero-based presentation order. PTS values
are bigint ticks or null when unknown. Operations after initialization are
synchronous. Use a module worker for large files.

## Third-party code and rebuilding

This WebAssembly module uses FFmpeg under the GNU LGPL version 2.1 or later.
See COPYING.LGPLv2.1 and EMSCRIPTEN-LICENSE in the package. FFmpeg is provided
without warranty. The matching source archive `intercut-wasm-source-VERSION.tar.gz`
is distributed on the [matching GitHub release](https://github.com/kmatzen/intercut/releases). Extract it, activate Emscripten 4.0.10,
put its upstream/bin on PATH, and run the following from the extracted root.

```sh
FFMPEG_SRC="$PWD/ffmpeg" bash wasm/build.sh
```

To relink against a modified FFmpeg, make the changes in `ffmpeg/` before
building in a fresh directory. Replace both `video.mjs` and `video.wasm`
with the generated files from `build/wasm/`.
