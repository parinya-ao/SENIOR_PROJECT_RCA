// Implements the streaming CRC-32/ISO-HDLC checksum used by image receipts.
#include "crc32.h"

#include <assert.h>
#include <limits.h>

#include "crc16.h"

namespace iw::crc {

namespace {

constexpr uint8_t CRC32_BITS_PER_BYTE = 8U;

static_assert(CHAR_BIT == 8, "CRC-32 requires 8-bit bytes.");
static_assert(CRC32_XOR_OUT == UINT32_MAX,
              "crc32_finalize assumes an all-ones output XOR mask.");

}  // namespace

uint32_t crc32_update(const uint8_t* data, size_t len, uint32_t crc) {
  assert(data != nullptr);
  assert(len <= MAX_CRC_CHUNK_BYTES);

  for (size_t i = 0U; i < len; ++i) {
    crc ^= static_cast<uint32_t>(data[i]);

    for (uint8_t bit = 0U; bit < CRC32_BITS_PER_BYTE; ++bit) {
      /* The reflected polynomial processes the input least-significant bit
       * first; the LSB test is spelled out as an explicit ternary rather
       * than the "-(crc & 1U)" unsigned-negation mask idiom, which is
       * harder to audit at a glance. */
      crc = ((crc & 1U) != 0U) ? ((crc >> 1U) ^ CRC32_POLYNOMIAL) : (crc >> 1U);
    }
  }

  return crc;
}

uint32_t crc32_finalize(uint32_t crc) { return crc ^ CRC32_XOR_OUT; }

}  // namespace iw::crc
