#pragma once

#include <byte_codec.h>
#include <stdint.h>

#include "upstream/ff.h"

namespace sd_lab {
using core::LoadLittleEndian16;
using core::LoadLittleEndian32;

inline constexpr int kShort = 0x80;
inline constexpr int kMismatch = 0x81;

inline int Complete(FRESULT result, UINT requested, UINT actual) {
  return result == FR_OK && actual != requested ? kShort
                                                : static_cast<int>(result);
}

inline int FirstFailure(int first, FRESULT cleanup) {
  return first == FR_OK ? static_cast<int>(cleanup) : first;
}

inline BYTE Pattern(uint32_t offset) {
  return static_cast<BYTE>((offset * 29U) ^ (offset >> 8U));
}

inline constexpr uint32_t kNoMismatch = 0xFFFFFFFFUL;

inline uint32_t FirstMismatch(const BYTE* data, uint32_t offset, UINT size) {
  for (UINT i = 0; i < size; ++i) {
    if (data[i] != Pattern(offset + i)) return offset + i;
  }
  return kNoMismatch;
}

inline bool Matches(const BYTE* data, uint32_t offset, UINT size) {
  return FirstMismatch(data, offset, size) == kNoMismatch;
}

struct Partition {
  LBA_t start, count;
};

struct StandaloneFile {
  const char* path;
  uint32_t length;
};

// "C" plus one file id: two 512-byte files and one 100 KiB file, all ASCII.
inline bool ParseStandalone(const char (&command)[3], StandaloneFile& file) {
  if (command[0] != 'C') return false;
  switch (command[1]) {
    case 'A':
      file = {"0:/A.BIN", 512UL};
      return true;
    case 'B':
      file = {"0:/B.BIN", 512UL};
      return true;
    case 'R':
      file = {"0:/R100K.BIN", 102400UL};
      return true;
    default:
      return false;
  }
}

inline bool Contains(Partition part, LBA_t start, UINT count) {
  return part.count != 0U && start >= part.start &&
         start - part.start < part.count &&
         count <= part.count - (start - part.start);
}

inline bool FatPartitionType(BYTE type) {
  return type == 0x01U || type == 0x04U || type == 0x06U || type == 0x0BU ||
         type == 0x0CU || type == 0x0EU;
}

template <typename ReadSector>
bool FindPartition(ReadSector&& read_sector, BYTE* sector, LBA_t capacity,
                   LBA_t volbase, Partition& volume) {
  if (!read_sector(0U, sector) || sector[510] != 0x55U || sector[511] != 0xAAU)
    return false;

  Partition parts[4]{};
  for (uint8_t index = 0; index < 4; ++index) {
    const BYTE* entry = sector + 446U + index * 16U;
    const auto start = LoadLittleEndian32(entry + 8U);
    const auto count = LoadLittleEndian32(entry + 12U);
    if (entry[4] == 0U && start == 0U && count == 0U) continue;
    if (entry[4] == 0U || start == 0U || count == 0U || start >= capacity ||
        count > capacity - start)
      return false;
    for (uint8_t prior = 0; prior < index; ++prior) {
      const Partition part = parts[prior];
      if (part.count != 0U && start < part.start + part.count &&
          part.start < start + count)
        return false;
    }
    parts[index] = {start, count};
    if ((start == volbase || (volbase == 0U && volume.count == 0U)) &&
        FatPartitionType(entry[4])) {
      volume = parts[index];
    }
  }
  if (volume.count == 0U || !read_sector(volume.start, sector)) return false;
  const uint16_t small = LoadLittleEndian16(sector + 19U);
  const uint32_t total = small != 0U ? small : LoadLittleEndian32(sector + 32U);
  if (total == 0U || total > volume.count) return false;
  volume.count = total;
  return true;
}

template <typename ReadSector>
bool MountedPartition(ReadSector&& read_sector, BYTE* sector, LBA_t capacity,
                      LBA_t volbase, Partition& volume) {
  return volbase != 0U &&
         FindPartition(read_sector, sector, capacity, volbase, volume);
}

}  // namespace sd_lab
