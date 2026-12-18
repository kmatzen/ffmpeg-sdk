export interface SourceSignal {
    format: string;
    bitDepth: number;
    matrix: string;
    range: string;
    primaries: string;
    transfer: string;
    chromaLocation: string;
    chromaWidthFactor: number;
    chromaHeightFactor: number;
}

export interface VideoFrame {
    width: number;
    height: number;
    /** Presentation time in ticks. Multiply by timeBaseNum / timeBaseDen for seconds. */
    pts: bigint | null;
    timeBaseNum: number;
    timeBaseDen: number;
    sourceSignal: SourceSignal;
    /** Owned RGB24 bytes. Remain valid after seeking or deleting the reader. */
    rgb: Uint8Array;
}

export interface VideoReader {
    read(): VideoFrame | null;
    seek(index: number): void;
    delete(): void;
}

export interface VideoWriter {
    write(rgb: Uint8Array): void;
    close(): void;
    delete(): void;
}

export interface VideoSDK {
    VideoReader: new (path: string) => VideoReader;
    VideoWriter: new (path: string, width: number, height: number,
                      fpsNumerator: number, fpsDenominator: number) => VideoWriter;
    FS: {
        writeFile(path: string, bytes: Uint8Array): void;
        readFile(path: string): Uint8Array;
        unlink(path: string): void;
    };
}

export default function init(options?: {
    locateFile?: (file: string, prefix: string) => string;
    wasmBinary?: Uint8Array;
}): Promise<VideoSDK>;
