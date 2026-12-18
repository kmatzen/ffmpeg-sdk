// The consumer uses only the installed C++ interface and its transitive link dependencies.
#include <ffir_video.hpp>
#include <cstdio>
#include <cstdlib>
#include <vector>

int main() {
    ffir_video_info info{};
    info.width = 35;
    info.height = 24;
    info.fps_num = 25;
    info.fps_den = 1;
    info.range = 2;
    info.primaries = 1;
    info.transfer = 13;
    const char *path = "consumer.mkv";
    const int pitch = 112;
    std::vector<uint8_t> rgb(info.height * pitch);
    for (size_t i = 0; i < rgb.size(); ++i)
        rgb[i] = i % 251;
    {
        ffir::VideoWriter writer(path, info);
        writer.write(rgb.data(), rgb.size(), pitch);
        writer.write(rgb.data(), rgb.size(), pitch);
        writer.close();
    }
    ffir::Frame retained;
    {
        ffir::VideoReader reader(path);
        auto first = reader.read();
        retained = first;
        auto second = reader.read();
        if (!first || !second || first.info.pts != 0 || reader.read())
            return 1;
        if (second.info.pts * second.info.tb_num * 25 != second.info.tb_den)
            return 2;
        reader.seek(0);
        if (reader.read().info.pts != 0)
            return 3;
    }
    std::remove(path);
    if (const char *backend = std::getenv("FFIR_TEST_DEVICE")) {
        ffir::Frame uploaded;
        {
            ffir::VideoDevice device(backend);
            uploaded = retained.upload(device);
        }
        int stride = 0;
        if (uploaded.plane(0, stride) || std::string(uploaded.device()) != backend)
            return 7;
        try {
            uploaded.convert("rgb24");
            return 8;
        } catch (const std::runtime_error &) {
            retained = uploaded.download();
        }
    }
    auto bgr = retained.convert("bgr24");
    int stride = 0;
    auto data = bgr.plane(0, stride);
    if (!data || stride < info.width * 3 || !bgr.signal().rgb)
        return 4;
    for (int y = 0; y < info.height; ++y)
        for (int x = 0; x < info.width; ++x)
            for (int ch = 0; ch < 3; ++ch)
                if (data[y * stride + 3 * x + ch] != rgb[y * pitch + 3 * x + 2 - ch])
                    return 5;
    try {
        retained.convert("unsupported");
        return 6;
    } catch (const std::runtime_error &) {
        return 0;
    }
}
