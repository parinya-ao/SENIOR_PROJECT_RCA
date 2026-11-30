#pragma once
#include <stdint.h>
#include <string.h>

struct Sd2Card {
  static constexpr uint32_t kSectors = 8;
  uint8_t medium[kSectors][512]{};
  uint32_t fail_read_at = 0xFFFFFFFFUL;
  uint32_t fail_write_at = 0xFFFFFFFFUL;
  unsigned reads = 0;
  unsigned writes = 0;

  bool readBlock(uint32_t block, uint8_t* data) {
    ++reads;
    if (block >= kSectors || block == fail_read_at) return false;
    memcpy(data, medium[block], 512);
    return true;
  }

  bool writeBlock(uint32_t block, const uint8_t* data) {
    ++writes;
    if (block >= kSectors || block == fail_write_at) return false;
    memcpy(medium[block], data, 512);
    return true;
  }
};
