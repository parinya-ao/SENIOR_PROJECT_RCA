// GENERATED; DO NOT EDIT. Source: POC_protocol_FOTA/config/config.toml
// Generator: tools/generation
// Source SHA256: 2aec7870b0218b6e4eba8b8c28a1575db73676c2067813a2e0880e56c30dc874
// Upstream commit: 04ea21ec7ee55ade50ad20257064381b2a8f1763
#ifndef FOTA_MEMORY_LAYOUT_H_
#define FOTA_MEMORY_LAYOUT_H_

#define FOTA_FLASH_BYTES 131072UL
#define FOTA_FLASH_PAGE_BYTES 512U
#define FOTA_EEPROM_BYTES 512U
#define FOTA_BOOT_PAGES 48U
#define FOTA_CODE_PAGES 0U
#define FOTA_BOOT_BYTES (FOTA_BOOT_PAGES * FOTA_FLASH_PAGE_BYTES)
#define FOTA_APP_START FOTA_BOOT_BYTES
#define FOTA_APP_END FOTA_FLASH_BYTES
#define FOTA_APP_BYTES (FOTA_FLASH_BYTES - FOTA_BOOT_BYTES)

#ifdef __cplusplus
#include <stdint.h>
namespace fota::config {
inline constexpr uint32_t kFlashBytes = FOTA_FLASH_BYTES;
inline constexpr uint16_t kFlashPageBytes = FOTA_FLASH_PAGE_BYTES;
inline constexpr uint32_t kBootBytes = FOTA_BOOT_BYTES;
inline constexpr uint32_t kAppStart = FOTA_APP_START;
inline constexpr uint32_t kAppEnd = FOTA_APP_END;
inline constexpr uint32_t kAppBytes = FOTA_APP_BYTES;
inline constexpr uint8_t kBootloaderBootPages = FOTA_BOOT_PAGES;
inline constexpr uint8_t kBootloaderCodePages = FOTA_CODE_PAGES;
inline constexpr uint16_t kAppPages = kAppBytes / kFlashPageBytes;
static_assert(kAppStart == kBootBytes);
static_assert(kAppStart + kAppBytes == kFlashBytes);
static_assert(kAppBytes % kFlashPageBytes == 0U);
}  // namespace fota::config
#endif
#endif
