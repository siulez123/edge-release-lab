// Harmless CPU-only cross-compilation fixture. No sensors, navigation or GPU access.
#include <array>
#include <cstdint>
#include <iostream>
#include <string_view>

int main(int argc, char* argv[]) {
    if (argc != 2 || std::string_view(argv[1]) != "--self-test") {
        std::cerr << "usage: telemetry-probe --self-test\n";
        return 2;
    }
    constexpr std::array<std::int32_t, 4> samples{21, 22, 23, 24};
    std::int32_t sum = 0;
    for (const auto sample : samples) sum += sample;
    if (sum != 90) return 1;
#if defined(__aarch64__)
    constexpr auto arch = "aarch64";
#elif defined(__x86_64__)
    constexpr auto arch = "x86_64";
#else
    constexpr auto arch = "other";
#endif
    std::cout << "{\"status\":\"passed\",\"arch\":\"" << arch
              << "\",\"sample_sum\":" << sum << "}\n";
    return 0;
}
