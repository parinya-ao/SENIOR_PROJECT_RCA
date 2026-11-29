#pragma once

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

inline bool Matches(const BYTE* data, uint32_t offset, UINT size) {
  for (UINT i = 0; i < size; ++i) {
    if (data[i] != Pattern(offset + i)) return false;
  }
  return true;
}

}  // namespace sd_lab
