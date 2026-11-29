#pragma once

#include <byte_codec.h>
#include <stdint.h>

#include "upstream/ff.h"

namespace sd_lab {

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
  char path[sizeof "0:/S00000.BIN"] = "0:/S00000.BIN";
  uint32_t length = 0;
};

inline bool ParseStandalone(const char (&command)[7], StandaloneFile& file) {
  constexpr uint32_t kSizes[]{0,   1,    16,   255,  256,  511,   512,
                              513, 1023, 1024, 4096, 4097, 12544, 65536};
  if (command[0] != 'C' && command[0] != 'W' && command[0] != 'V') return false;
  for (unsigned i = 1; i <= 5; ++i) {
    if (command[i] < '0' || command[i] > '9') return false;
  }
  const unsigned index = 10U * (command[1] - '0') + (command[2] - '0');
  if (index == 0U || index > sizeof kSizes / sizeof kSizes[0] ||
      (command[3] == '0' && command[4] == '0' && command[5] == '0'))
    return false;
  file.length = kSizes[index - 1U];
  for (unsigned i = 1; i <= 5; ++i) file.path[3U + i] = command[i];
  return true;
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
    const auto start = iw::core::LoadLittleEndian32(entry + 8U);
    const auto count = iw::core::LoadLittleEndian32(entry + 12U);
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
  const uint16_t small = iw::core::LoadLittleEndian16(sector + 19U);
  const uint32_t total =
      small != 0U ? small : iw::core::LoadLittleEndian32(sector + 32U);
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
