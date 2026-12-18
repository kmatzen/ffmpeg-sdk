#include "ffir_video.hpp"
#include <cstring>
#include <emscripten/bind.h>
#include <vector>

using emscripten::val;

namespace {
class Reader {
    ffir::VideoReader reader;

  public:
    explicit Reader(const std::string &path) : reader(path) {}
    void seek(int index) { reader.seek(index); }
    val read() {
        auto source = reader.read();
        if (!source)
            return val::null();
        auto frame = source.convert("rgb24");
        int stride;
        auto pixels = frame.plane(0, stride);
        const size_t row = frame.info.width * 3;
        std::vector<uint8_t> packed(row * frame.info.height);
        for (int y = 0; y < frame.info.height; ++y)
            std::memcpy(packed.data() + y * row, pixels + y * static_cast<ptrdiff_t>(stride), row);
        val result = val::object();
        auto signal = source.signal();
        val tags = val::object();
        tags.set("format", std::string(signal.format));
        tags.set("bitDepth", signal.bit_depth);
        tags.set("matrix", std::string(signal.matrix));
        tags.set("range", std::string(signal.range));
        tags.set("primaries", std::string(signal.primaries));
        tags.set("transfer", std::string(signal.transfer));
        tags.set("chromaLocation", std::string(signal.chroma_location));
        tags.set("chromaWidthFactor", signal.chroma_width_factor);
        tags.set("chromaHeightFactor", signal.chroma_height_factor);
        result.set("sourceSignal", tags);
        result.set("width", frame.info.width);
        result.set("height", frame.info.height);
        result.set("pts", frame.info.pts == INT64_MIN ? val::null() : val(frame.info.pts));
        result.set("timeBaseNum", frame.info.tb_num);
        result.set("timeBaseDen", frame.info.tb_den);
        // Return independent storage across reads and WASM memory growth.
        result.set("rgb",
                   val::global("Uint8Array")
                       .new_(val(emscripten::typed_memory_view(packed.size(), packed.data()))));
        return result;
    }
};

ffir_video_info dimensions(int width, int height, int num, int den) {
    ffir_video_info info{};
    info.width = width;
    info.height = height;
    info.fps_num = num;
    info.fps_den = den;
    info.range = 2;
    info.primaries = 1;
    info.transfer = 13;
    return info;
}

class Writer {
    ffir::VideoWriter writer;

  public:
    Writer(const std::string &path, int w, int h, int num, int den)
        : writer(path, dimensions(w, h, num, den), "ffv1", "rgb24") {}
    void write(const val &rgb) {
        auto bytes = emscripten::convertJSArrayToNumberVector<uint8_t>(rgb);
        if (bytes.size() != static_cast<size_t>(writer.width()) * writer.height() * 3)
            throw std::invalid_argument("Expected one packed RGB24 frame");
        writer.write(bytes.data(), bytes.size(), 3 * writer.width());
    }
    void close() { writer.close(); }
};
} // namespace

EMSCRIPTEN_BINDINGS(video) {
    emscripten::class_<Reader>("VideoReader")
        .constructor<std::string>()
        .function("seek", &Reader::seek)
        .function("read", &Reader::read);
    emscripten::class_<Writer>("VideoWriter")
        .constructor<std::string, int, int, int, int>()
        .function("write", &Writer::write)
        .function("close", &Writer::close);
}
