// GENERATED; DO NOT EDIT. Source: POC_protocol_FOTA/config/config.toml
// Generator: tools/generation
// Source SHA256: fceee88f50b6c47e0951356b58c12ab73e4d06517f4ac7a272fed5b04a7f2f97
// Upstream commit: 88960da28d19194a16e62df656fe0de8d81c285b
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
