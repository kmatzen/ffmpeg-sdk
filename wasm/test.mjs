import assert from 'node:assert/strict';
import init from '../build/wasm/video.mjs';

const sdk = await init();
const rgb = Uint8Array.from({length: 64 * 48 * 3}, (_, i) => i % 251);
const writer = new sdk.VideoWriter('/video.mkv', 64, 48, 25, 1);
try {
    writer.write(rgb);
    writer.write(new Uint8Array(rgb.length));
    writer.close();
} finally {
    writer.delete();
}
const reader = new sdk.VideoReader('/video.mkv');
try {
    const first = reader.read();
    assert.equal(first.sourceSignal.bitDepth, 8);
    assert.equal(first.sourceSignal.chromaWidthFactor, 0);
    assert.equal(first.width, 64);
    assert.equal(first.height, 48);
    assert.equal(reader.read().rgb[1], 0);
    assert.equal(reader.read(), null);
    reader.seek(0);
    assert.deepEqual(reader.read().rgb, rgb);
    assert.deepEqual(first.rgb, rgb);
} finally {
    reader.delete();
}
console.log('WASM FFV1 write, retained RGB, EOF and backward seek passed');
