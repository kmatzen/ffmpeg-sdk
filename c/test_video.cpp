#include "ffir_video.hpp"
#include <cstdio>
#include <vector>

int main() {
    ffir_video_info info{};
    info.width = 32;
    info.height = 24;
    info.fps_num = 25;
    info.fps_den = 1;
    info.range = 2;
    info.primaries = 1;
    info.transfer = 13;
    const char *name = "test_video.mkv";
    {
        ffir::VideoWriter writer(name, info);
        std::vector<uint8_t> pixels(24 * 100, 42);
        writer.write(pixels.data(), pixels.size(), 100);
        pixels[0] = 125;
        writer.write(pixels.data(), pixels.size(), 100);
        writer.close();
    }
    ffir::Frame held;
    {
        ffir::VideoReader reader(name);
        if (reader.signal().bit_depth != 8)
            return 4;
        reader.seek(1);
        held = reader.read().convert("rgb24");
        if (reader.read())
            return 1;
        reader.seek(0);
        auto first = reader.read().convert("rgb24");
        int stride;
        if (first.plane(0, stride)[0] != 42)
            return 2;
    }
    std::remove(name);
    if (std::string(held.device()) != "cpu" || held.download().info.pts != held.info.pts)
        return 7;
    if (held.dynamic_hdr())
        return 6;
    const auto signal = held.signal();
    if (!signal.rgb || signal.chroma_width_factor || signal.bit_depth != 8)
        return 5;
    int stride;
    return held.plane(0, stride)[0] == 125 ? 0 : 3;
}
