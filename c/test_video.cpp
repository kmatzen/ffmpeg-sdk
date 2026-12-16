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
        reader.seek(1);
        held = reader.read().convert("bgr24");
        if (reader.read())
            return 1;
        reader.seek(0);
        auto first = reader.read().convert("bgr24");
        int stride;
        if (first.plane(0, stride)[0] != 42)
            return 2;
    }
    std::remove(name);
    int stride;
    return held.plane(0, stride)[0] == 125 ? 0 : 3;
}
