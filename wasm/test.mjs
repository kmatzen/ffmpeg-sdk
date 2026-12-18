import init from '../build/wasm/video.mjs';
import {roundtrip} from './roundtrip.mjs';

await roundtrip(init);
console.log('WASM FFV1 write, retained RGB, EOF and backward seek passed');
