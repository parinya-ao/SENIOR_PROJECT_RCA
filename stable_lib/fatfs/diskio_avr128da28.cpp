#include <Arduino.h>
#include <SPI.h>

// Bridges FatFs block operations to the AVR128DA28 SD transport.
#include "diskio_avr128da28.h"

namespace {

constexpr uint8_t CMD0 = 0;           /* GO_IDLE_STATE */
constexpr uint8_t CMD1 = 1;           /* SEND_OP_COND (MMC) */
constexpr uint8_t CMD8 = 8;           /* SEND_IF_COND */
constexpr uint8_t CMD16 = 16;         /* SET_BLOCKLEN */
constexpr uint8_t CMD17 = 17;         /* READ_SINGLE_BLOCK */
constexpr uint8_t CMD24 = 24;         /* WRITE_BLOCK */
constexpr uint8_t CMD55 = 55;         /* APP_CMD */
constexpr uint8_t CMD58 = 58;         /* READ_OCR */
constexpr uint8_t ACMD41 = 0x80 + 41; /* SD_SEND_OP_COND, sent as CMD55+CMD41 */

constexpr uint8_t CT_MMC = 0x01;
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

void cs_select() { digitalWrite(FATFS_SD_CS_PIN, LOW); }

void cs_deselect() {
  digitalWrite(FATFS_SD_CS_PIN, HIGH);
  SPI.transfer(0xFF);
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
  cs_deselect();
  if (!select_card()) {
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
    if ((res & 0x80U) == 0U) {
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

uint8_t detect_card_type() {
  uint8_t type = 0;
  if (send_command(CMD0, 0) != 0x01) {
    return type;
  }

  if (send_command(CMD8, 0x1AA) == 0x01) {
    /* SD v2+: read the 4-byte R7 echo-back payload. */
    uint8_t ocr[4];
    for (uint8_t i = 0U; i < 4U; ++i) {
      ocr[i] = SPI.transfer(0xFF);
    }
    if (ocr[2] != 0x01 || ocr[3] != 0xAA) {
      return type;
    }
    if (wait_for_card_ready(ACMD41, 1UL << 30) &&
        send_command(CMD58, 0U) == 0U) {
      for (uint8_t i = 0U; i < 4U; ++i) {
        ocr[i] = SPI.transfer(0xFF);
      }
      type = (ocr[0] & 0x40U) ? (CT_SD2 | CT_BLOCK) : CT_SD2;
    }
    return type;
  }

  /* No CMD8 response: SD v1 or MMC. */
  uint8_t init_cmd;
  if (send_command(ACMD41, 0) <= 1U) {
    type = CT_SD1;
    init_cmd = ACMD41;
  } else {
    type = CT_MMC;
    init_cmd = CMD1;
  }
  if (!wait_for_card_ready(init_cmd, 0U) || send_command(CMD16, 512U) != 0U) {
    type = 0;
  }
  return type;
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
  card_type = detect_card_type();
  cs_deselect();
  SPI.endTransaction();

  disk_state = card_type ? (disk_state & ~STA_NOINIT) : STA_NOINIT;
  return disk_state;
}

DRESULT disk_read(BYTE pdrv, BYTE* buff, LBA_t sector, UINT count) {
  if (pdrv != 0 || count == 0) {
    return RES_PARERR;
  }
  if (disk_state & STA_NOINIT) {
    return RES_NOTRDY;
  }
  if (!(card_type & CT_BLOCK)) {
    sector *= 512; /* byte addressing on SDSC cards */
  }

  SPI.beginTransaction(kFullSpiSettings);
  DRESULT result = RES_OK;
  for (UINT remaining = count; remaining > 0U; --remaining) {
    if (send_command(CMD17, static_cast<uint32_t>(sector)) != 0U ||
        !read_data_block(buff, 512)) {
      result = RES_ERROR;
      break;
    }
    buff += 512;
    sector++;
  }
  cs_deselect();
  SPI.endTransaction();
  return result;
}

DRESULT disk_write(BYTE pdrv, const BYTE* buff, LBA_t sector, UINT count) {
  if (pdrv != 0 || count == 0) {
    return RES_PARERR;
  }
  if (disk_state & STA_NOINIT) {
    return RES_NOTRDY;
  }
#ifdef FATFS_SD_LAB_TRACE
  if (!sd_lab_can_write(sector, count)) {
    return RES_WRPRT;
  }
#endif
  if (!(card_type & CT_BLOCK)) {
    sector *= 512;
  }

  SPI.beginTransaction(kFullSpiSettings);
  DRESULT result = RES_OK;
  for (UINT remaining = count; remaining > 0U; --remaining) {
    if (send_command(CMD24, static_cast<uint32_t>(sector)) != 0U) {
      result = RES_ERROR;
      break;
    }

    SPI.transfer(DATA_START_TOKEN);
    for (UINT i = 0U; i < 512U; ++i) {
      SPI.transfer(buff[i]);
    }
    SPI.transfer(0xFF); /* CRC, ignored */
    SPI.transfer(0xFF);

    uint8_t resp = SPI.transfer(0xFF);
    if ((resp & DATA_RESP_MASK) != DATA_RESP_ACCEPTED) {
      result = RES_ERROR;
      break;
    }

    const unsigned long start = millis();
    bool ready = false;
    for (uint32_t poll = 0U; poll < max_polls(WRITE_BUSY_TIMEOUT_MS); ++poll) {
      if (SPI.transfer(0xFF) != 0x00) {
        ready = true;
        break;
      }
      if ((millis() - start) >= WRITE_BUSY_TIMEOUT_MS) {
        break;
      }
    }
    if (!ready) {
      result = RES_ERROR;
      break;
    }
    if (result != RES_OK) {
      break;
    }

    buff += 512;
    sector++;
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
  if ((cmd == GET_SECTOR_SIZE || cmd == GET_BLOCK_SIZE) && buff == nullptr) {
    return RES_PARERR;
  }

  switch (cmd) {
    case CTRL_SYNC: {
      /* Returning RES_OK here is FatFs's evidence that everything it has
       * handed to disk_write() is committed to the medium. In SPI mode a
       * card holds MISO low until it has finished its internal program
       * cycle, so waiting for it to release the line IS the flush --
       * there is no separate cache-flush command to send. */
      SPI.beginTransaction(kFullSpiSettings);
      bool ready = select_card();
      cs_deselect();
      SPI.endTransaction();
      return ready ? RES_OK : RES_ERROR;
    }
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
 * upstream/diskio.h contract -- FatFs has no notion of the card's power rail
 * being switchable, so cutting it safely is the caller's job. */
void fatfs_sd_release(void) {
  pinMode(FATFS_SD_CS_PIN, INPUT);
  SPI.end(); /* clears SPIn.CTRLA and returns SCK + MOSI to INPUT */
  fatfs_sd_invalidate(false);
}

void fatfs_sd_invalidate(bool removed) {
  disk_state = STA_NOINIT | (removed ? STA_NODISK : 0);
  card_type = 0;
}

}  // extern "C"
