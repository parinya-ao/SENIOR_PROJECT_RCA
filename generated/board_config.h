// GENERATED; DO NOT EDIT. Source: POC_protocol_FOTA/config/config.toml
// Generator: tools/generation
// Source SHA256: 77bfe8d311934e246cb9bbfd9d694da093e6964e299d0b1bb09369525251a3d0
// Upstream commit: 50566bdf446a10b6be1d964049ed7feda408ef37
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
inline constexpr bool kPowerLoRa = false;
inline constexpr bool kPowerSd = true;
inline constexpr bool kPowerGnss = false;
#endif
#endif

#endif  // FOTA_BOARD_CONFIG_H_
