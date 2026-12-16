#include "ffir_opencv.hpp"
#include <cstdio>

int main() {
    ffir_video_info info{};
    info.width = 32;
    info.height = 24;
    info.fps_num = 25;
    info.fps_den = 1;
    info.range = 2;
    info.primaries = 1;
    info.transfer = 13;
    const char *name = "test_opencv.mkv";
    cv::Mat image(30, 40, CV_8UC3, cv::Scalar(20, 31, 42));
    cv::Mat roi = image(cv::Rect(1, 2, info.width, info.height));
    {
        ffir::VideoWriter writer(name, info);
        ffir::write_bgr(writer, roi);
        writer.close();
    }
    ffir::VideoReader reader(name);
    auto result = ffir::read_bgr(reader);
    std::remove(name);
    return cv::norm(result, roi, cv::NORM_INF) == 0 ? 0 : 1;
}
