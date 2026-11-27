// Minimal SD API double for host tests of the first-party sd-utils helpers.
#ifndef SENIOR_PROJECT_RCA_TESTS_SD_STUB_SD_H_
#define SENIOR_PROJECT_RCA_TESTS_SD_STUB_SD_H_

#include <stddef.h>
#include <stdint.h>
#include <string.h>

#include "Arduino.h"

struct SdPartition {
  uint8_t type = 0;
  uint32_t firstSector = 0;
  uint32_t totalSectors = 0;
};

struct mbr_t {
  uint8_t mbrSig0 = 0;
  uint8_t mbrSig1 = 0;
  SdPartition part[4]{};
  uint8_t unused[512 - 4 - 4 * sizeof(SdPartition)]{};
};

static_assert(sizeof(mbr_t) == 512);

class Sd2Card {
 public:
  bool readBlock(uint32_t sector, uint8_t* data) {
    if (sector >= 4 || sector == fail_read) return false;
    memcpy(data, sectors[sector], 512);
    return true;
  }
  bool writeBlock(uint32_t sector, const uint8_t* data) {
    if (sector >= 4 || sector == fail_write) return false;
    memcpy(sectors[sector], data, 512);
    return true;
  }

  uint32_t fail_read = UINT32_MAX;
  uint32_t fail_write = UINT32_MAX;
  uint8_t sectors[4][512]{};
};

class SdVolume {};

class SdFile {
 public:
  bool openRoot(SdVolume&) { return true; }
  bool open(SdFile*, const char*, uint8_t) { return true; }
  void close() {}

  void SetInput(const char* data, size_t length) {
    data_ = data;
    length_ = length;
    position_ = 0;
  }

  int read() {
    if (position_ == length_) return -1;
    return static_cast<unsigned char>(data_[position_++]);
  }

 private:
  const char* data_ = nullptr;
  size_t length_ = 0;
  size_t position_ = 0;
};

#endif  // SENIOR_PROJECT_RCA_TESTS_SD_STUB_SD_H_
