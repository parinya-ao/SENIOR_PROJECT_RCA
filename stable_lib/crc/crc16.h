#ifndef IW_CRC_CRC16_H_
#define IW_CRC_CRC16_H_
/*
 * C headers, not <cstdint>/<cstddef>: the DxCore AVR toolchain (avr-g++ 7.3.0
 * + avr-libc) ships no C++ standard library headers at all, so <cstdint> is a
 * hard build failure for the AVR128DA28 this library targets. Plain uint8_t /
 * size_t from the C headers work on both the target and the host, and match
 * the convention already used by iw_avr128da28's NVM APIs.
 */
#include <stddef.h>
#include <stdint.h>

/*
 * Per-call WCET budget, not a memory-safety bound: crc16()/crc32_update()
 * cannot verify that `data` actually has `len` readable bytes, only the
 * caller can. This limit exists so one call has a predictable upper bound on
 * the AVR128DA28, and covers the 512-byte NVM/SD page path with headroom.
 */
namespace iw::crc {

inline constexpr size_t MAX_CRC_CHUNK_BYTES = 1024U;

/*
 * Variant: CRC-16/KERMIT (also catalogued as CRC-16/CCITT-TRUE). Reflected
 * polynomial 0x1021 (0x8408 in its bit-serial reflected form), init 0x0000,
 * refin=true, refout=true, xorout=0x0000. No output XOR means the running
 * register *is* the finalized checksum -- there is no crc16_finalize().
 *
 * Check value: crc16("123456789") == 0x2189, the standard CRC-16/KERMIT check
 * string, cross-checked against an independently written bit-serial model in
 * device-lora_dev/test/python/crc_reference.py.
 *
 * Call sequence (seed-in/seed-out, so it streams through
 * iw::avr128da28::readFar page-by-page without buffering a whole image):
 *
 *   uint16_t crc = 0x0000U;
 *   crc = crc16(chunk_0, chunk_0_len, crc);
 *   crc = crc16(chunk_1, chunk_1_len, crc);
 *   ...
 *   // crc is already the finalized checksum.
 */

/**
 * @brief Fold `len` bytes of `data` into a running CRC-16/KERMIT register.
 * @param data Pointer to the input byte buffer. Must not be null, even when
 *             `len` is 0.
 * @param len Number of bytes in `data` to process. Must be
 *            <= MAX_CRC_CHUNK_BYTES. `len == 0` is a no-op: `crc` is
 *            returned unchanged.
 * @param crc The running CRC register carried in from the previous call (or
 *            0x0000 for the first call of a new checksum).
 * @return The updated running CRC register. This value is already the
 *         finalized checksum once all chunks have been processed -- pass it
 *         straight back in as `crc` for the next chunk, or compare/transmit
 *         it directly after the last one.
 */
[[nodiscard]] uint16_t crc16(const uint8_t* data, size_t len, uint16_t crc);

/* CRC-16/CCITT-FALSE: non-reflected polynomial 0x1021, init 0xFFFF,
 * xorout 0. Seed-in/seed-out permits streaming; each call is bounded by
 * MAX_CRC_CHUNK_BYTES and requires a non-null data pointer. */
[[nodiscard]] uint16_t Crc16CcittFalse(const uint8_t* data, size_t length,
                                       uint16_t crc = 0xFFFFU) noexcept;

}  // namespace iw::crc

#endif  // IW_CRC_CRC16_H_
