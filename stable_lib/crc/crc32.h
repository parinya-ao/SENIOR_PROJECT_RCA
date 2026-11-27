#ifndef IW_CRC_CRC32_H_
#define IW_CRC_CRC32_H_
// Declares the streaming CRC-32/ISO-HDLC implementation and its fixed bounds.
#include <stddef.h>
#include <stdint.h>

#include "crc16.h"  // Reuse MAX_CRC_CHUNK_BYTES as the single bound.

namespace iw::crc {

inline constexpr uint32_t CRC32_INITIAL = 0xFFFFFFFFU;
inline constexpr uint32_t CRC32_XOR_OUT = 0xFFFFFFFFU;
inline constexpr uint32_t CRC32_POLYNOMIAL = 0xEDB88320U;

/*
 * Variant: CRC-32/ISO-HDLC (the zlib / Ethernet / zip / PNG CRC-32).
 * Reflected polynomial 0xEDB88320, init 0xFFFFFFFF, refin=true, refout=true,
 * xorout 0xFFFFFFFF. This is the exact variant python's zlib.crc32() and the
 * host-side tools under ../tools/ implement, so a firmware value and a
 * `python3 -c "import zlib; ..."` value can be compared directly.
 *
 * Check value: crc32("123456789") == 0xCBF43926 (the standard CRC-32 check
 * string used by every published implementation, including zlib).
 *
 * Call sequence (mirrors crc16's seed-in/seed-out shape so both CRCs can be
 * streamed through iw::avr128da28::readFar page-by-page without buffering a
 * whole image):
 *
 *   uint32_t crc = CRC32_INITIAL;
 *   crc = crc32_update(chunk_0, chunk_0_len, crc);
 *   crc = crc32_update(chunk_1, chunk_1_len, crc);
 *   ...
 *   crc = crc32_finalize(crc);   // apply the output XOR exactly once, at
 *                                // the end -- never between chunks.
 *
 * Performance note (crc): a 16-entry nibble lookup table would run faster than
 * this tableless bitwise loop; add one only if target profiling shows CRC-32 is
 * an actual bottleneck.
 */

/**
 * @brief Fold `len` bytes of `data` into a running (non-finalized) CRC-32
 *        register.
 * @param data Pointer to the input byte buffer. Must not be null.
 * @param len Number of bytes in `data` to process. Must be
 *            <= MAX_CRC_CHUNK_BYTES (shared bound with crc16, see Crc16.hpp).
 * @param crc The running CRC register carried in from the previous call
 *            (or CRC32_INITIAL for the first call of a new checksum).
 * @return The updated running CRC register, in raw (non-finalized) form.
 *         Pass this value straight back in as `crc` for the next chunk, or
 *         into crc32_finalize() once all chunks have been processed.
 */
[[nodiscard]] uint32_t crc32_update(const uint8_t* data, size_t len,
                                    uint32_t crc);

/**
 * @brief Apply the final output XOR to a running CRC-32 register.
 * @param crc The running CRC register after all input bytes have been
 *            folded in via crc32_update().
 * @return The finalized CRC-32 checksum, ready to compare/transmit.
 */
[[nodiscard]] uint32_t crc32_finalize(uint32_t crc);

}  // namespace iw::crc

#endif  // IW_CRC_CRC32_H_
