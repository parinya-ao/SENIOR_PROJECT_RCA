// GENERATED; DO NOT EDIT. Source: POC_protocol_FOTA/config/config.toml
// Generator: tools/generation
// Source SHA256: fceee88f50b6c47e0951356b58c12ab73e4d06517f4ac7a272fed5b04a7f2f97
// Upstream commit: 86bc2a4e16f59a6147ea1003fbed7d785b477c52
#ifndef FOTA_BOARD_CONFIG_H_
#define FOTA_BOARD_CONFIG_H_

#include "fota_memory_layout.h"

#define LORA_FLASH_BYTES FOTA_FLASH_BYTES
#define LORA_FLASH_PAGE_BYTES FOTA_FLASH_PAGE_BYTES
#define LORA_EEPROM_BYTES FOTA_EEPROM_BYTES
#define LORA_SENDER_ADDRESS 0
#define LORA_RECEIVER_ADDRESS 1

#if defined(LORA_ROLE_SENDER) == defined(LORA_ROLE_RECEIVER)
#error "Define exactly one of LORA_ROLE_SENDER and LORA_ROLE_RECEIVER."
#elif defined(LORA_ROLE_SENDER)
#define LORA_SPI_ROUTE SPI1_SWAP_DEFAULT
#define LORA_BOOTSIZE_PAGES 0U
#define LORA_CODESIZE_PAGES 0U
#define LORA_PIN_MOSI PIN_PC0
#define LORA_PIN_MISO PIN_PC1
#define LORA_PIN_SCK PIN_PC2
#define LORA_PIN_CS PIN_PC3
#define LORA_PIN_RST PIN_PD0
#define LORA_PIN_IRQ PIN_PD2
#define LORA_PIN_DIO1 PIN_PD3
#define LORA_PIN_LED1 PIN_PA5
#define LORA_PIN_LED2 PIN_PA4
#elif defined(LORA_ROLE_RECEIVER)
#define LORA_SPI_ROUTE SPI1_SWAP_DEFAULT
#define LORA_BOOTSIZE_PAGES 48U
#define LORA_CODESIZE_PAGES 0U
#define LORA_POWER_ACTIVE_LEVEL 0
#define LORA_PIN_MOSI PIN_PC0
#define LORA_PIN_MISO PIN_PC1
#define LORA_PIN_SCK PIN_PC2
#define LORA_PIN_CS PIN_PD0
#define LORA_PIN_RST PIN_PD1
#define LORA_PIN_IRQ PIN_PD3
#define LORA_PIN_DIO1 PIN_PD2
#define LORA_PIN_ENABLE PIN_PA7
#define LORA_PIN_SD_CS PIN_PC3
#define LORA_PIN_SD_ENABLE PIN_PD6
#define LORA_PIN_SD_DETECT PIN_PA4
#define LORA_PIN_LED1 PIN_PA6
#define LORA_PIN_LED2 PIN_PA5
#define LORA_PIN_GPS_ENABLE PIN_PD5

#ifdef __cplusplus
inline constexpr bool kPowerLoRa = true;
inline constexpr bool kPowerSd = true;
inline constexpr bool kPowerGnss = false;
#endif
#endif

#endif  // FOTA_BOARD_CONFIG_H_
