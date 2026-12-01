#ifndef FOTA_RECEIVER_SD_ROUNDTRIP_H_
#define FOTA_RECEIVER_SD_ROUNDTRIP_H_
#include <stdint.h>

namespace fota {

/// Outcome of one create/write/read-back pass over a file on the SD card.
struct RoundTripResult {
  uint32_t written;
  uint32_t read;
  uint32_t mismatches;
  bool ok;
};

/// Deterministic byte at `offset`, so read-back needs no stored copy.
constexpr uint8_t RoundTripByte(uint32_t offset) {
  return static_cast<uint8_t>((offset * 29U) ^ (offset >> 8U));
}

constexpr uint16_t RoundTripChunk(uint32_t remaining, uint16_t chunk) {
  return remaining < chunk ? static_cast<uint16_t>(remaining) : chunk;
}

/// Writes `total` pattern bytes; `result.written` counts what the file took.
template <typename Io>
bool RoundTripWrite(Io& io, uint8_t* buffer, uint16_t chunk, uint32_t total,
                    RoundTripResult& result) {
  for (uint32_t offset = 0U; offset < total;) {
    const uint16_t size = RoundTripChunk(total - offset, chunk);
    for (uint16_t i = 0U; i < size; ++i) buffer[i] = RoundTripByte(offset + i);
    const uint16_t done = io.Write(buffer, size);
    result.written += done;
    if (done != size) return false;
    offset += size;
  }
  return true;
}

/// Reads the file back and counts every byte that differs from the pattern.
template <typename Io>
bool RoundTripVerify(Io& io, uint8_t* buffer, uint16_t chunk, uint32_t total,
                     RoundTripResult& result) {
  for (uint32_t offset = 0U; offset < total;) {
    const uint16_t size = RoundTripChunk(total - offset, chunk);
    const uint16_t got = io.Read(buffer, size);
    result.read += got;
    for (uint16_t i = 0U; i < got; ++i)
      if (buffer[i] != RoundTripByte(offset + i)) ++result.mismatches;
    if (got != size) return false;
    offset += size;
  }
  return true;
}

/// Creates the file, writes `total` pattern bytes, closes it, reopens it and
/// compares every byte. `Io` supplies Create/OpenRead/Write/Read/Size/Close;
/// `buffer` must hold at least `chunk` bytes. Succeeds only with zero
/// mismatches and the exact byte counts.
template <typename Io>
RoundTripResult RoundTrip(Io& io, uint8_t* buffer, uint16_t chunk,
                          uint32_t total) {
  RoundTripResult result{};
  if (!io.Create()) return result;
  const bool wrote = RoundTripWrite(io, buffer, chunk, total, result);
  const bool closed = io.Close();
  if (!wrote || !closed || !io.OpenRead() || io.Size() != total) {
    io.Close();
    return result;
  }
  const bool verified = RoundTripVerify(io, buffer, chunk, total, result);
  result.ok = io.Close() && verified && result.mismatches == 0U;
  return result;
}

}  // namespace fota

#endif  // FOTA_RECEIVER_SD_ROUNDTRIP_H_
