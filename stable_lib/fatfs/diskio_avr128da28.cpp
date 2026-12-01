#include <Arduino.h>
#include <SPI.h>

// Bridges FatFs block operations to the AVR128DA28 SD transport.
#include "diskio_avr128da28.h"

volatile SdFailure sd_failure;

namespace {

constexpr uint8_t CMD0 = 0;           /* GO_IDLE_STATE */
constexpr uint8_t CMD8 = 8;           /* SEND_IF_COND */
constexpr uint8_t CMD9 = 9;           /* SEND_CSD */
constexpr uint8_t CMD13 = 13;         /* SEND_STATUS */
constexpr uint8_t CMD16 = 16;         /* SET_BLOCKLEN */
constexpr uint8_t CMD17 = 17;         /* READ_SINGLE_BLOCK */
constexpr uint8_t CMD24 = 24;         /* WRITE_BLOCK */
constexpr uint8_t CMD55 = 55;         /* APP_CMD */
constexpr uint8_t CMD58 = 58;         /* READ_OCR */
constexpr uint8_t ACMD41 = 0x80 + 41; /* SD_SEND_OP_COND, sent as CMD55+CMD41 */

constexpr uint8_t CT_SD1 = 0x02;
constexpr uint8_t CT_SD2 = 0x04;
constexpr uint8_t CT_BLOCK = 0x08;

/* Card-ready and data-token waits are bounded in milliseconds, not in SPI
 * transfers. An iteration count is a timeout only by accident: it drifts with
 * F_CPU, with FATFS_SD_FULL_SPI_HZ, and with whether the compiler inlined
 * SPI.transfer(). The SD spec allows a card up to 250 ms of write busy, and a
 * count that expires sooner than that reports RES_ERROR for a card that was
 * merely still committing a sector -- the worst possible moment to give up. */
constexpr unsigned long READY_WAIT_MS = 500;
constexpr unsigned long DATA_TOKEN_WAIT_MS = 200;
constexpr unsigned long ACMD41_TIMEOUT_MS = 1000;
constexpr unsigned long WRITE_BUSY_TIMEOUT_MS = 500;
constexpr uint16_t kCommandResponsePollBudget = 10U;
// At most F_CPU/2 SPI clocks, eight clocks per byte. The extra millisecond
// covers a wait that starts just after a millis() tick. This only bounds a
// stalled clock; elapsed time remains the normal timeout.
constexpr uint32_t kMaxPollsPerMs = F_CPU / 16000UL + (F_CPU % 16000UL != 0UL);
constexpr uint32_t max_polls(unsigned long timeout_ms) {
  return kMaxPollsPerMs * (timeout_ms + 1UL);
}
constexpr uint8_t DATA_START_TOKEN = 0xFE;
constexpr uint8_t DATA_RESP_MASK = 0x1F;
constexpr uint8_t DATA_RESP_ACCEPTED = 0x05;

const SPISettings kInitSpiSettings(FATFS_SD_INIT_SPI_HZ, MSBFIRST, SPI_MODE0);
const SPISettings kFullSpiSettings(FATFS_SD_FULL_SPI_HZ, MSBFIRST, SPI_MODE0);

// P10-FATFS-001: FatFs requires one module-local state owner for its C diskio
// callbacks; all access is serialized by the caller's filesystem operation.
// P10-FATFS-001: module-local adapter state is retained between C callbacks.
DSTATUS disk_state = STA_NOINIT;
// P10-FATFS-001: module-local adapter state is retained between C callbacks.
uint8_t card_type = 0U;
// P10-FATFS-001: module-local adapter state is retained between C callbacks.
uint32_t sector_count = 0U;

void cs_select() { digitalWrite(FATFS_SD_CS_PIN, LOW); }

void cs_deselect() {
  digitalWrite(FATFS_SD_CS_PIN, HIGH);
  SPI.transfer(0xFF);
}

// Failure breadcrumb state. Normal operation stores one flag per command and
// one byte per read; the rest runs on failure paths only.
bool command_not_ready = false;
uint8_t last_token = 0xFF;

void note_failure(uint8_t command, SdStage stage, uint8_t value, LBA_t sector) {
  if (sd_failure.streak == 0U) {
    sd_failure.first_stage = static_cast<uint8_t>(stage);
    sd_failure.first_value = value;
    sd_failure.first_command = command;
    sd_failure.first_sector = static_cast<uint32_t>(sector);
  }
  if (sd_failure.streak != 0xFFU) {
    sd_failure.streak = static_cast<uint8_t>(sd_failure.streak + 1U);
  }
  sd_failure.stage = static_cast<uint8_t>(stage);
  sd_failure.value = value;
  sd_failure.command = command;
  sd_failure.sector = static_cast<uint32_t>(sector);
  sd_failure.count = static_cast<uint8_t>(sd_failure.count + 1U);
}

bool wait_ready() {
  const unsigned long start = millis();
  for (uint32_t poll = 0U; poll < max_polls(READY_WAIT_MS); ++poll) {
    if (SPI.transfer(0xFF) == 0xFF) {
      return true;
    }
    if ((millis() - start) >= READY_WAIT_MS) {
      break;
    }
  }
  return false;
}

bool select_card() {
  cs_select();
  SPI.transfer(0xFF);
  if (wait_ready()) {
    return true;
  }
  cs_deselect();
  return false;
}

uint8_t send_command_raw(uint8_t cmd, uint32_t arg) {
  command_not_ready = false;
  cs_deselect();
  // A card still in power-up state holds DO low until it receives CMD0 (seen on
  // the Receiver board), so CMD0 cannot wait for DO to read ready first.
  if (cmd == CMD0) {
    cs_select();
    SPI.transfer(0xFF);
  } else if (!select_card()) {
    command_not_ready = true;
#ifdef FATFS_SD_LAB_TRACE
    sd_lab_command(cmd, 0xFF);
#endif
    return 0xFF;
  }

  SPI.transfer(0x40 | cmd);
  SPI.transfer(static_cast<uint8_t>(arg >> 24U));
  SPI.transfer(static_cast<uint8_t>(arg >> 16U));
  SPI.transfer(static_cast<uint8_t>(arg >> 8U));
  SPI.transfer(static_cast<uint8_t>(arg));

  uint8_t crc = 0x01;
  if (cmd == CMD0) crc = 0x95;
  if (cmd == CMD8) crc = 0x87;
  SPI.transfer(crc);

  uint8_t res = 0xFF;
  for (uint16_t poll = 0U; poll < kCommandResponsePollBudget; ++poll) {
    res = SPI.transfer(0xFF);
    // While DO is released by a card that was holding it low, the first byte
    // can be a half-low fragment (0x3F on the Receiver board) ahead of the real
    // R1. After CMD0 the only valid R1 is idle (0x01), so wait for exactly
    // that.
    if (cmd == CMD0 ? res == 0x01U : (res & 0x80U) == 0U) {
      break;
    }
  }
#ifdef FATFS_SD_LAB_TRACE
  sd_lab_command(cmd, res);
#endif
  return res;
}

uint8_t send_command(uint8_t cmd, uint32_t arg) {
  if ((cmd & 0x80) != 0U) {
    cmd &= 0x7F;
    const uint8_t response = send_command_raw(CMD55, 0);
    if (response > 1U) {
      return response;
    }
  }
  return send_command_raw(cmd, arg);
}

bool read_data_block(BYTE* buff, UINT count) {
  if (buff == nullptr || count == 0U || count > 512U) {
    return false;
  }
  const unsigned long start = millis();
  uint8_t token = 0xFF;
  for (uint32_t poll = 0U; poll < max_polls(DATA_TOKEN_WAIT_MS); ++poll) {
    token = SPI.transfer(0xFF);
    if (token != 0xFF) {
      break;
    }
    if ((millis() - start) >= DATA_TOKEN_WAIT_MS) {
      break;
    }
  }
  last_token = token;
  if (token != DATA_START_TOKEN) {
    return false;
  }

  for (UINT i = 0U; i < count; ++i) {
    buff[i] = SPI.transfer(0xFF);
  }
  SPI.transfer(0xFF); /* CRC, ignored */
  SPI.transfer(0xFF);
  return true;
}

bool configure_card_interface() {
  digitalWrite(FATFS_SD_CS_PIN, HIGH);
  pinMode(FATFS_SD_CS_PIN, OUTPUT);
#if FATFS_SD_SPI_SWAP
  /* swap() MUST run before begin(): it starts with `if (initialized) return
   * false;`, and begin() -> init() is what sets that flag. Called the other
   * way round the swap is silently discarded and the driver stays on SPI0's
   * default mux -- PA4/PA5/PA6, which on this board are SD_DETECT/LED2/LED1,
   * so begin() claims LED1 as the SPI clock and the card is never clocked.
   * SPI.end() clears `initialized`, making this safe even if some other code
   * already called begin(). */
  SPI.end();
  if (!SPI.swap(SPI1_SWAP_DEFAULT)) {
    return false;
  }
#endif
  SPI.begin();
  SPI.beginTransaction(kInitSpiSettings);

  for (uint8_t i = 0U; i < 10U; ++i) {
    SPI.transfer(0xFF); /* >=74 dummy clocks with CS high */
  }
  return true;
}

bool wait_for_card_ready(uint8_t command, uint32_t argument) {
  const unsigned long start = millis();
  for (uint32_t poll = 0U; poll < max_polls(ACMD41_TIMEOUT_MS); ++poll) {
    if (send_command(command, argument) == 0U) {
      return true;
    }
    if ((millis() - start) >= ACMD41_TIMEOUT_MS) {
      break;
    }
  }
  return false;
}

bool read_ocr(uint8_t* ocr) {
  if (send_command(CMD58, 0U) != 0U) {
    return false;
  }
  for (uint8_t i = 0U; i < 4U; ++i) {
    ocr[i] = SPI.transfer(0xFF);
  }
  /* Power-up complete (bit 31) and a 3.2-3.4 V window (bits 20-21). */
  return (ocr[0] & 0x80U) != 0U && (ocr[1] & 0x30U) != 0U;
}

bool csd_sectors(const uint8_t* csd, bool block_addressed, uint32_t& sectors) {
  const uint8_t structure = csd[0] >> 6U;
  if (block_addressed != (structure == 1U)) {
    return false;
  }
  if (structure == 1U) {
    const uint32_t c_size = (static_cast<uint32_t>(csd[7] & 0x3FU) << 16U) |
                            (static_cast<uint32_t>(csd[8]) << 8U) | csd[9];
    if (c_size == 0x3FFFFFUL) {
      return false; /* 2^32 sectors do not fit LBA_t */
    }
    sectors = (c_size + 1U) << 10U;
    return true;
  }
  const uint8_t read_bl_len = csd[5] & 0x0FU;
  if (structure != 0U || read_bl_len < 9U || read_bl_len > 11U) {
    return false;
  }
  const uint32_t c_size = (static_cast<uint32_t>(csd[6] & 0x03U) << 10U) |
                          (static_cast<uint32_t>(csd[7]) << 2U) |
                          (csd[8] >> 6U);
  const uint8_t c_size_mult =
      static_cast<uint8_t>(((csd[9] & 0x03U) << 1U) | (csd[10] >> 7U));
  sectors = (c_size + 1U) << (c_size_mult + 2U + read_bl_len - 9U);
  return true;
}

bool read_capacity(bool block_addressed, uint32_t& sectors) {
  uint8_t csd[16];
  return send_command(CMD9, 0U) == 0U && read_data_block(csd, sizeof csd) &&
         csd_sectors(csd, block_addressed, sectors);
}

uint8_t detect_card_type(uint32_t& sectors) {
  uint8_t ocr[4];
  if (send_command(CMD0, 0) != 0x01) {
    return 0;
  }

  const uint8_t cmd8 = send_command(CMD8, 0x1AA);
  uint8_t type = CT_SD1;
  uint32_t init_argument = 0U;
  if (cmd8 == 0x01) {
    /* SD v2+: read the 4-byte R7 echo-back payload. */
    for (uint8_t i = 0U; i < 4U; ++i) {
      ocr[i] = SPI.transfer(0xFF);
    }
    if (ocr[2] != 0x01 || ocr[3] != 0xAA) {
      return 0;
    }
    type = CT_SD2;
    init_argument = 1UL << 30;
  } else if (cmd8 != 0x05 || send_command(ACMD41, 0) > 1U) {
    return 0; /* only "illegal command" marks a pre-v2 SD card */
  }

  if (!wait_for_card_ready(ACMD41, init_argument) || !read_ocr(ocr)) {
    return 0;
  }
  if ((ocr[0] & 0x40U) != 0U) {
    type |= CT_BLOCK;
  } else if (send_command(CMD16, 512U) != 0U) {
    return 0;
  }
  return read_capacity((type & CT_BLOCK) != 0U, sectors) ? type : 0;
}

bool in_range(LBA_t sector, UINT count) {
  return sector < sector_count && count <= sector_count - sector;
}

uint32_t command_argument(LBA_t sector) {
  return (card_type & CT_BLOCK) != 0U ? sector : sector << 9U;
}

}  // namespace

extern "C" {

DSTATUS disk_status(BYTE pdrv) {
  if (pdrv != 0) {
    return STA_NOINIT;
  }
  return disk_state;
}

DSTATUS disk_initialize(BYTE pdrv) {
  if (pdrv != 0) {
    return STA_NOINIT;
  }
  if ((disk_state & STA_NODISK) || !(disk_state & STA_NOINIT)) {
    return disk_state;
  }

  if (!configure_card_interface()) {
    return disk_state;
  }
  uint32_t sectors = 0U;
  const uint8_t type = detect_card_type(sectors);
  cs_deselect();
  SPI.endTransaction();

  card_type = type;
  sector_count = type != 0U ? sectors : 0U;
  disk_state = type != 0U ? (disk_state & ~STA_NOINIT) : STA_NOINIT;
  return disk_state;
}

DRESULT disk_read(BYTE pdrv, BYTE* buff, LBA_t sector, UINT count) {
  if (pdrv != 0 || count == 0 || buff == nullptr) {
    return RES_PARERR;
  }
  if (disk_state & STA_NOINIT) {
    return RES_NOTRDY;
  }
  if (!in_range(sector, count)) {
    return RES_PARERR;
  }

  SPI.beginTransaction(kFullSpiSettings);
  DRESULT result = RES_OK;
  for (UINT remaining = count; remaining > 0U; --remaining) {
    const uint8_t r1 = send_command(CMD17, command_argument(sector));
    if (r1 != 0U) {
      note_failure(CMD17,
                   command_not_ready ? kSdStageNotReady : kSdStageCommand, r1,
                   sector);
      result = RES_ERROR;
      break;
    }
    if (!read_data_block(buff, 512)) {
      note_failure(CMD17, kSdStageDataToken, last_token, sector);
      result = RES_ERROR;
      break;
    }
    buff += 512;
    sector++;
  }
  if (result == RES_OK) {
    sd_failure.streak = 0U;
  }
  cs_deselect();
  SPI.endTransaction();
  return result;
}

DRESULT disk_write(BYTE pdrv, const BYTE* buff, LBA_t sector, UINT count) {
  if (pdrv != 0 || count == 0 || buff == nullptr) {
    return RES_PARERR;
  }
  if (disk_state & STA_NOINIT) {
    return RES_NOTRDY;
  }
  if (!in_range(sector, count)) {
    return RES_PARERR;
  }
#ifdef FATFS_SD_LAB_TRACE
  if (!sd_lab_can_write(sector, count)) {
    return RES_WRPRT;
  }
#endif

  SPI.beginTransaction(kFullSpiSettings);
  DRESULT result = RES_OK;
  for (UINT remaining = count; remaining > 0U; --remaining) {
    const uint8_t r1 = send_command(CMD24, command_argument(sector));
    if (r1 != 0U) {
      note_failure(CMD24,
                   command_not_ready ? kSdStageNotReady : kSdStageCommand, r1,
                   sector);
      result = RES_ERROR;
      break;
    }

    // SD Physical Layer §7.5.4 requires eight clocks after CMD24's R1
    // before the start token so the card is ready for the data block.
    SPI.transfer(0xFF);              // N_WR: one idle byte
    SPI.transfer(DATA_START_TOKEN);  // 0xFE
    for (UINT i = 0U; i < 512U; ++i) {
      SPI.transfer(buff[i]);
    }
    SPI.transfer(0xFF); /* CRC, ignored */
    SPI.transfer(0xFF);

    uint8_t resp = SPI.transfer(0xFF);
    if ((resp & DATA_RESP_MASK) != DATA_RESP_ACCEPTED) {
      note_failure(CMD24, kSdStageDataResponse, resp, sector);
      result = RES_ERROR;
      break;
    }

    const unsigned long start = millis();
    bool ready = false;
    uint8_t busy_byte = 0x00;
    for (uint32_t poll = 0U; poll < max_polls(WRITE_BUSY_TIMEOUT_MS); ++poll) {
      busy_byte = SPI.transfer(0xFF);
      if (busy_byte != 0x00) {
        ready = true;
        break;
      }
      if ((millis() - start) >= WRITE_BUSY_TIMEOUT_MS) {
        break;
      }
    }
    if (!ready) {
      note_failure(CMD24, kSdStageBusy, busy_byte, sector);
      result = RES_ERROR;
      break;
    }
    if (result != RES_OK) {
      break;
    }

    buff += 512;
    sector++;
  }
  if (result == RES_OK) {
    sd_failure.streak = 0U;
  }
  cs_deselect();
  SPI.endTransaction();
  return result;
}

DRESULT disk_ioctl(BYTE pdrv, BYTE cmd, void* buff) {
  if (pdrv != 0) {
    return RES_PARERR;
  }
  if (disk_state & STA_NOINIT) {
    return RES_NOTRDY;
  }
  if ((cmd == GET_SECTOR_SIZE || cmd == GET_BLOCK_SIZE ||
       cmd == GET_SECTOR_COUNT) &&
      buff == nullptr) {
    return RES_PARERR;
  }

  switch (cmd) {
    case CTRL_SYNC: {
      /* Returning RES_OK here is FatFs's evidence that everything it has
       * handed to disk_write() is committed to the medium. A card holds MISO
       * low until its internal program cycle ends, and send_command() waits
       * for that release. A zero R2 then proves a card answered: an absent
       * card reads as all ones and must not look synchronized. */
      SPI.beginTransaction(kFullSpiSettings);
      const bool synced =
          send_command(CMD13, 0U) == 0U && SPI.transfer(0xFF) == 0U;
      cs_deselect();
      SPI.endTransaction();
      return synced ? RES_OK : RES_ERROR;
    }
    case GET_SECTOR_COUNT:
      *static_cast<LBA_t*>(buff) = sector_count;
      return RES_OK;
    case GET_SECTOR_SIZE:
      // P10-FATFS-001: FatFs supplies a typed ioctl buffer for these two
      // fixed-width values; the command selects the pointed-to type.
      *static_cast<WORD*>(buff) = 512;
      return RES_OK;
    case GET_BLOCK_SIZE:
      *static_cast<DWORD*>(buff) = 1;
      return RES_OK;
    default:
      return RES_PARERR;
  }
}

/* Documented in diskio_avr128da28.h. Deliberately not part of the
 * diskio.h contract -- FatFs has no notion of the card's power rail
 * being switchable, so cutting it safely is the caller's job. */
void fatfs_sd_release(void) {
  pinMode(FATFS_SD_CS_PIN, INPUT);
  SPI.end(); /* clears SPIn.CTRLA and returns SCK + MOSI to INPUT */
  fatfs_sd_invalidate(false);
}

void fatfs_sd_invalidate(bool removed) {
  disk_state = STA_NOINIT | (removed ? STA_NODISK : 0);
  card_type = 0;
  sector_count = 0U;
}

}  // extern "C"
