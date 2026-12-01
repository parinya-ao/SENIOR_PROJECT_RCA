#pragma once

// AVR128DA28 SPI disk adapter for FatFs. The default wiring is Tracker SD
// on PC3 (CS) and PC0-PC2 (SPI1). Callers own exclusive use of the shared bus.
#include <stdbool.h>

#include "ff.h"

// diskio.h uses typedefs from ff.h.
#include "diskio.h"

#ifndef FATFS_SD_CS_PIN
#define FATFS_SD_CS_PIN PIN_PC3
#endif

/* Set to 0 if the card is on SPI0's default pins rather than PC0/PC1/PC2.
 * When 1, the driver selects the SPI1 peripheral on its default mux via
 * SPI.swap(SPI1_SWAP_DEFAULT) -- a DxCore *swap state*, not a 0/1 toggle;
 * this macro only chooses whether that call happens at all. */
#ifndef FATFS_SD_SPI_SWAP
#define FATFS_SD_SPI_SWAP 1
#endif

/* SD spec requires 100-400 kHz during card identification. */
#ifndef FATFS_SD_INIT_SPI_HZ
#define FATFS_SD_INIT_SPI_HZ 400000UL
#endif

/* Conservative default full-speed transfer rate; raise via build flag once
 * validated against the actual card/wiring in use. */
#ifndef FATFS_SD_FULL_SPI_HZ
#define FATFS_SD_FULL_SPI_HZ 4000000UL
#endif

#ifdef __cplusplus
extern "C" {
#endif

/**
 * @brief Release the SD bus so the card's power rail can be cut safely.
 *
 * Call this after f_mount(nullptr, ...) and immediately before driving the
 * card's power-enable pin inactive (PIN_SD_EN HIGH on device-lora_dev). It
 * does two things:
 *
 *  - Floats CS, SCK and MOSI. With the card's VCC gated off but those lines
 *    still driven HIGH by the MCU, current flows into the card through its
 *    ESD protection diodes and it stays partly alive, out of spec. SPI.end()
 *    sets SCK and MOSI back to INPUT; CS is this driver's own pin, so it is
 *    floated here.
 *  - Clears STA_NOINIT bookkeeping. disk_initialize() early-returns while the
 *    driver believes the card is up, so without this a power-cycled card is
 *    never re-identified (no CMD0/ACMD41) and every later access fails.
 *
 * Safe to call at any time, including when the card was never initialised or
 * the mount failed: it only writes pin state and driver flags.
 */
void fatfs_sd_release(void);

/** Invalidate all open objects when removal is confirmed. No SPI traffic. */
void fatfs_sd_invalidate(bool removed);

#ifdef __cplusplus
}

/// Where the last failed disk_read or disk_write stopped.
enum SdStage : uint8_t {
  kSdStageNone = 0,
  kSdStageNotReady,      ///< DO still low (busy) before the command
  kSdStageCommand,       ///< R1 was not 0x00 (0xFF: no response)
  kSdStageDataResponse,  ///< write data response was not "accepted" (0xFF:
                         ///< none)
  kSdStageBusy,          ///< card stayed busy after the data block
  kSdStageDataToken,     ///< read start token missing (value: byte seen)
};

/// Last failed disk_read or disk_write, for a read-only look over UPDI after an
/// error. Failure paths store a few bytes; a successful call only clears
/// `streak`.
struct SdFailure {
  uint8_t count;    ///< failed calls since boot, wrapping
  uint8_t stage;    ///< SdStage
  uint8_t value;    ///< R1, data response, token or last byte seen
  uint8_t command;  ///< 24 for a write, 17 for a read
  uint32_t sector;  ///< first sector of the failing block
  uint8_t streak;   ///< consecutive failed calls ending now (0 after a success)
  uint8_t first_stage;  ///< where the current streak began
  uint8_t first_value;
  uint8_t first_command;
  uint32_t first_sector;
};
extern volatile SdFailure sd_failure;

#ifdef FATFS_SD_LAB_TRACE
void sd_lab_command(uint8_t command, uint8_t response);
bool sd_lab_can_write(LBA_t start, UINT count);
#endif
#endif
