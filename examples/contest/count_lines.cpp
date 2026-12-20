// The C++ code being replaced: counts the line ends in a buffer.
#include <cstddef>
#include <cstdint>
extern "C" uint64_t count_lines(const uint8_t* data, size_t n) {
    uint64_t lines = 0;
    for (size_t i = 0; i < n; i++) lines += data[i] == '\n';
    return lines;
}
