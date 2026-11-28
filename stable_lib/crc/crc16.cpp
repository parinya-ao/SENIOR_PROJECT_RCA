// Implements the streaming CRC-16/KERMIT checksum used by packet formats.
#include "crc16.h"

#include <assert.h>

namespace iw::crc {

uint16_t crc16(const uint8_t* data, size_t len, uint16_t crc) {
  assert(data != nullptr);
  assert(len <= MAX_CRC_CHUNK_BYTES);

  for (size_t i = 0U; i < len; ++i) {
    uint8_t x = data[i] ^ static_cast<uint8_t>(crc & 0x00FFU);

    /* Byte-at-a-time form of the reflected 0x8408 bit-serial CRC-16/KERMIT
     * loop: folding 8 shift-and-XOR bit steps into one table-free nibble
     * shuffle on `x`. */
    x ^= static_cast<uint8_t>(static_cast<uint32_t>(x) << 4U);

    const uint32_t wide = x;
    crc = static_cast<uint16_t>((static_cast<uint32_t>(crc) >> 8U) ^
                                (wide << 8U) ^ (wide << 3U) ^ (wide >> 4U));
  }

  return crc;
}

uint16_t Crc16CcittFalse(const uint8_t* data, size_t length,
                         uint16_t crc) noexcept {
  assert(data != nullptr);
  assert(length <= MAX_CRC_CHUNK_BYTES);

  for (size_t i = 0U; i < length; ++i) {
    crc ^= static_cast<uint16_t>(static_cast<uint16_t>(data[i]) << 8U);
    for (uint8_t bit = 0U; bit < 8U; ++bit) {
      const uint32_t shifted = static_cast<uint32_t>(crc) << 1U;
      crc = static_cast<uint16_t>(shifted ^
                                  (((crc & 0x8000U) != 0U) ? 0x1021U : 0U));
    }
  }
  return crc;
}

}  // namespace iw::crc
