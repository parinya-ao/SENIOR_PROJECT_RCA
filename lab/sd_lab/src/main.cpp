#include <Arduino.h>
#include <SD.h>
#include <SPI.h>
#include <avr128da28_device.h>
#include <byte_codec.h>
#include <fatfs_file.h>
#include <stdio.h>
#include <string.h>
#include <updi_uart.h>

#include "board_config.h"
#include "protocol_constants.h"
#include "sd_file_check.h"
#include "sd_power.h"
#include "shared/debug/debug.h"

namespace {

using iw::core::LoadLittleEndian16;
using iw::core::LoadLittleEndian32;

constexpr sd_lab::Power kPower{kPowerLoRa, kPowerSd, kPowerGnss};
constexpr char kPath[] = "0:/SDTEST.BIN";
constexpr UINT kSizes[]{1, 127, 128, 511, 512, 513, 1024, 4096};
constexpr uint32_t kTrialBytes = 11UL * 512UL;
constexpr uint32_t kCampaignBytes = kTrialBytes + 6912UL;

bool MatrixPhase(char phase) { return phase >= '1' && phase <= '8'; }
constexpr int kBounds = 0x82;
constexpr int kSequence = 0x83;
constexpr int kTransport = 0x84;
constexpr uint32_t kStreamWaitMs = 45000UL;
constexpr UINT kOutputBytes = 48U;

struct Registers {
  uint8_t adir, aout, cdir, cout, ddir, dout, miso, detect, mux, ctla, ctlb;
  uint8_t clock_a, clock_b;
  uint8_t ain, cin, din, spi0a, spi0b, reset;
};

Registers Snapshot() {
  return {
      PORTA.DIR,         PORTA.OUT,
      PORTC.DIR,         PORTC.OUT,
      PORTD.DIR,         PORTD.OUT,
      PORTC.PIN1CTRL,    static_cast<uint8_t>(digitalRead(LORA_PIN_SD_DETECT)),
      PORTMUX.SPIROUTEA, SPI1.CTRLA,
      SPI1.CTRLB,        CLKCTRL.MCLKCTRLA,
      CLKCTRL.MCLKCTRLB, PORTA.IN,
      PORTC.IN,          PORTD.IN,
      SPI0.CTRLA,        SPI0.CTRLB,
      RSTCTRL.RSTFR};
}

char line[debug::kMessageLimit];
Sd2Card card;
FATFS filesystem;
FIL file;
BYTE sector[512];

using sd_lab::Partition;
Partition approved{}, writable{};
uint32_t capacity;
LBA_t approved_capacity;
uint32_t media_id, approved_id;
uint32_t expected_length;
bool selected;
bool reference_ok;

struct Trace {
  Registers at_cmd0;
  uint16_t attempts;
  uint8_t first, last, command, response;
} trace;

void Emit(const char* text) {
  debug::Log("RECEIVER", text);
  debug::Service();
}

void PulseLed(uint16_t on_ms, uint16_t off_ms) {
  digitalWrite(LORA_PIN_LED1, LOW);
  delay(on_ms);
  digitalWrite(LORA_PIN_LED1, HIGH);
  delay(off_ms);
}

void ReportRegisters(const char* stage, const Registers& r) {
  snprintf(line, sizeof line,
           "SD_REG %s a=%02X/%02X c=%02X/%02X d=%02X/%02X pin1=%02X pa4=%u "
           "mux=%02X spi=%02X/%02X clk=%02X/%02X",
           stage, r.adir, r.aout, r.cdir, r.cout, r.ddir, r.dout, r.miso,
           r.detect, r.mux, r.ctla, r.ctlb, r.clock_a, r.clock_b);
  Emit(line);
  snprintf(
      line, sizeof line,
      "SD_PINS %s in=%02X/%02X/%02X spi0=%02X/%02X cs=%u/%u reset=%02X/%02X",
      stage, r.ain, r.cin, r.din, r.spi0a, r.spi0b,
      (r.din & PIN0_bm) != 0U ? 1U : 0U, (r.cin & PIN3_bm) != 0U ? 1U : 0U,
      GPIOR0, r.reset);
  Emit(line);
}

void ReportTrace(char phase) {
  if (trace.attempts != 0U) ReportRegisters("cmd0", trace.at_cmd0);
  snprintf(
      line, sizeof line,
      "SD_CMD %c cmd0_attempts=%u first=%02X last=%02X final_cmd=%u r1=%02X",
      phase, trace.attempts, trace.first, trace.last, trace.command,
      trace.response);
  Emit(line);
}

struct Pins {
  Registers released, lora, sd, idle;

  void Release() {
    pinMode(LORA_PIN_CS, INPUT);
    pinMode(LORA_PIN_SD_CS, INPUT);
    pinMode(LORA_PIN_MOSI, INPUT);
    pinMode(LORA_PIN_MISO, INPUT);
    pinMode(LORA_PIN_SCK, INPUT);
    pinMode(LORA_PIN_RST, INPUT);
    pinMode(LORA_PIN_IRQ, INPUT);
    pinMode(LORA_PIN_DIO1, INPUT);
    released = Snapshot();
  }
  void Gnss(bool on) {
    // Legacy GNSS UART2 pins and PPS stay released for this rail-only test.
    pinMode(PIN_PF0, INPUT);
    pinMode(PIN_PF1, INPUT);
    pinMode(PIN_PD4, INPUT);
    digitalWrite(LORA_PIN_GPS_ENABLE, on ? LOW : HIGH);
    pinMode(LORA_PIN_GPS_ENABLE, OUTPUT);
  }
  void LoRa(bool on) {
    digitalWrite(LORA_PIN_ENABLE, on ? LOW : HIGH);
    pinMode(LORA_PIN_ENABLE, OUTPUT);
    lora = Snapshot();
  }
  void Sd(bool on) {
    digitalWrite(LORA_PIN_SD_ENABLE, on ? LOW : HIGH);
    pinMode(LORA_PIN_SD_ENABLE, OUTPUT);
    sd = Snapshot();
  }
  bool Route() {
    return iw::avr128da28::ConfigureSpiRoute() ==
           iw::avr128da28::PlatformResult::kOk;
  }
  void WaitUs(uint16_t value) { delayMicroseconds(value); }
  void WaitMs(uint16_t value) { delay(value); }
  void CheckLoRaLiveness() {
    for (uint8_t pulse = 0U; pulse < 8U; ++pulse) PulseLed(250U, 250U);
  }
  void IdleBus() {
    digitalWrite(LORA_PIN_CS, HIGH);
    digitalWrite(LORA_PIN_SD_CS, HIGH);
    digitalWrite(LORA_PIN_MOSI, HIGH);
    digitalWrite(LORA_PIN_SCK, HIGH);
    pinMode(LORA_PIN_CS, OUTPUT);
    pinMode(LORA_PIN_SD_CS, OUTPUT);
    pinMode(LORA_PIN_MOSI, OUTPUT);
    pinMode(LORA_PIN_SCK, OUTPUT);
    idle = Snapshot();
  }
};

bool Start(char phase, sd_lab::Power power) {
  trace = {};
  Pins pins{};
  const auto state = sd_lab::Start(pins, power);
  if (phase == 'r' || phase == 'R' || phase == 'p' || phase == 'n' ||
      state != sd_lab::Bus::kReady) {
    snprintf(line, sizeof line, "SD_POWER %c lora=%u sd=%u gnss=%u bus=%u",
             phase, power.lora ? 1U : 0U, power.sd ? 1U : 0U,
             power.gnss ? 1U : 0U, static_cast<unsigned>(state));
    Emit(line);
    ReportRegisters("released", pins.released);
    if (state != sd_lab::Bus::kRouteFailed) {
      ReportRegisters("lora", pins.lora);
      ReportRegisters("sd", pins.sd);
    }
    if (state == sd_lab::Bus::kReady) ReportRegisters("idle", pins.idle);
  }
  return state == sd_lab::Bus::kReady;
}

void Stop(bool report) {
  Pins pins{};
  fatfs_sd_release();
  digitalWrite(LORA_PIN_LED1, HIGH);
  pinMode(LORA_PIN_LED1, OUTPUT);
  pins.Release();
  pins.Sd(false);
  pins.LoRa(false);
  pins.Gnss(false);
  if (report) ReportRegisters("off", Snapshot());
  delay(300U);
}

void ReportPartitions() {
  snprintf(line, sizeof line, "SD_MBR sectors=%lu signature=%02X%02X",
           static_cast<unsigned long>(capacity), sector[510], sector[511]);
  Emit(line);
  size_t used = 0U;
  for (uint8_t index = 0U; index < 4U; ++index) {
    const BYTE* entry = sector + 446U + index * 16U;
    used += static_cast<size_t>(
        snprintf(line + used, sizeof line - used, "%s %02X/%08lX/%08lX",
                 index == 0U ? "SD_PART" : "", entry[4],
                 static_cast<unsigned long>(LoadLittleEndian32(entry + 8U)),
                 static_cast<unsigned long>(LoadLittleEndian32(entry + 12U))));
  }
  Emit(line);
}

int ProbeReference(char phase) {
  reference_ok = false;
  selected = false;
  if (phase == 'R') pinMode(LORA_PIN_MISO, INPUT_PULLUP);
  const bool initialized = card.init(SPI_HALF_SPEED, LORA_PIN_SD_CS);
  ReportTrace(phase);
  if (initialized) {
    capacity = card.cardSize();
    if (capacity != 0U && card.readBlock(0U, sector)) {
      ReportPartitions();
      reference_ok = true;
    }
  }
  snprintf(line, sizeof line, "SD_REF init=%u type=%u error=%02X data=%02X",
           initialized ? 1U : 0U, card.type(), card.errorCode(),
           card.errorData());
  Emit(line);
  return reference_ok ? FR_OK : FR_DISK_ERR;
}

int Reference(char phase) {
  return Start(phase, kPower) ? ProbeReference(phase) : kSequence;
}

#ifdef SD_LAB_DIRECT
bool IsReady() { return (disk_status(0) & STA_NOINIT) == 0; }
#define SD_MOUNT() f_mount(&filesystem, "0:", 1)
#define SD_UNMOUNT() f_mount(nullptr, "0:", 0)
#define SD_OPEN(path, mode) f_open(&file, path, mode)
#define SD_READ(size, actual) f_read(&file, sector, size, &actual)
#define SD_WRITE(size, actual) f_write(&file, sector, size, &actual)
#define SD_SEEK(offset) f_lseek(&file, offset)
#define SD_SYNC() f_sync(&file)
#define SD_CLOSE() f_close(&file)
#else
using iw::fatfs::IsReady;
#define SD_MOUNT() iw::fatfs::Mount(filesystem)
#define SD_UNMOUNT() iw::fatfs::Unmount()
#define SD_OPEN(path, mode) iw::fatfs::Open(file, path, mode)
#define SD_READ(size, actual) iw::fatfs::Read(file, sector, size, actual)
#define SD_WRITE(size, actual) iw::fatfs::Write(file, sector, size, actual)
#define SD_SEEK(offset) iw::fatfs::Seek(file, offset)
#define SD_SYNC() iw::fatfs::Sync(file)
#define SD_CLOSE() iw::fatfs::Close(file)
#endif

bool SamePartition(Partition left, Partition right) {
  return left.start == right.start && left.count == right.count;
}

bool ReadSector(LBA_t lba, BYTE* data) {
  return disk_read(0, data, lba, 1) == RES_OK;
}

bool ReadTwice(LBA_t lba, BYTE* data) {
  // The FatFs window is free until the forced mount.
  const bool stable = ReadSector(lba, data) &&
                      ReadSector(lba, filesystem.win) &&
                      memcmp(data, filesystem.win, sizeof sector) == 0;
  snprintf(line, sizeof line, "SD_SECTOR lba=%lu compared=%u",
           static_cast<unsigned long>(lba), stable ? 512U : 0U);
  Emit(line);
  return stable;
}

void ReportTransfer(char op, UINT requested, UINT actual, FRESULT result,
                    uint32_t elapsed) {
  snprintf(line, sizeof line, "SD_IO %c bytes=%u/%u fr=%u us=%lu", op, actual,
           requested, static_cast<unsigned>(result),
           static_cast<unsigned long>(elapsed));
  Emit(line);
}

int Verify(uint32_t length, const char* path = kPath, bool stream = false);

int ReadInput(uint32_t started) {
  while (!updi_uart_rx_poll()) {
    debug::Service();
    if (!updi_uart_enabled() || millis() - started >= kStreamWaitMs) return -1;
  }
  return updi_uart_rx();
}

int ReadNibble(int byte) {
  if (byte >= '0' && byte <= '9') return byte - '0';
  if (byte >= 'A' && byte <= 'F') return byte - 'A' + 10;
  return -1;
}

bool ReadPayload(uint32_t offset, UINT size) {
  snprintf(line, sizeof line, "SD_IN %lu %u",
           static_cast<unsigned long>(offset), size);
  Emit(line);
  const uint32_t started = millis();
  bool valid = true;
  for (UINT i = 0U; i < size; ++i) {
    const int high = ReadInput(started);
    const int low = ReadInput(started);
    if (high < 0 || low < 0) return false;
    const int a = ReadNibble(high), b = ReadNibble(low);
    if (a < 0 || b < 0) {
      valid = false;
    } else {
      sector[i] = static_cast<BYTE>(16 * a + b);
    }
  }
  return valid;
}

bool SendPayload(uint32_t offset, UINT size) {
  size_t end = static_cast<size_t>(snprintf(
      line, sizeof line, "SD_OUT %lu ", static_cast<unsigned long>(offset)));
  static_assert(18U + 2U * kOutputBytes < sizeof line);
  for (UINT i = 0U; i < size; ++i, end += 2U) {
    debug::FormatHex(line + end, sector[i], 2U);
  }
  Emit(line);
  return ReadInput(millis()) == '+';
}

int Verify(uint32_t length, const char* path, bool stream) {
  const FRESULT opened = SD_OPEN(path, FA_READ);
  if (opened != FR_OK) return opened;
  int result = f_size(&file) == length ? FR_OK : sd_lab::kMismatch;
  for (uint32_t offset = 0; result == FR_OK && offset < length;) {
    const auto limit = stream ? kOutputBytes : sizeof sector;
    const UINT size = static_cast<UINT>(min(length - offset, limit));
    UINT actual = 0;
    const uint32_t start = micros();
    const FRESULT read = SD_READ(size, actual);
    const uint32_t elapsed = micros() - start;
    if (offset == 0U || read != FR_OK || actual != size) {
      ReportTransfer('r', size, actual, read, elapsed);
    }
    result = sd_lab::Complete(read, size, actual);
    if (result == FR_OK) {
      if (stream) {
        if (!SendPayload(offset, size)) result = kTransport;
      } else if (!sd_lab::Matches(sector, offset, size)) {
        result = sd_lab::kMismatch;
      }
    }
    offset += size;
  }
  if (result == FR_OK) {
    UINT actual = 0;
    const FRESULT read = SD_READ(1U, actual);
    result = sd_lab::Complete(read, 0U, actual);
  }
  return sd_lab::FirstFailure(result, SD_CLOSE());
}

int Write(uint32_t length, bool create, const char* path = kPath,
          bool stream = false) {
  const FRESULT opened =
      SD_OPEN(path, FA_WRITE | (create ? FA_CREATE_NEW : FA_OPEN_EXISTING));
  if (opened != FR_OK) return opened;
  uint32_t offset = stream ? 0U : expected_length;
  int result = f_size(&file) == offset ? SD_SEEK(offset) : sd_lab::kMismatch;
  for (uint32_t remaining = length; result == FR_OK && remaining != 0U;) {
    const UINT size = static_cast<UINT>(min(remaining, sizeof sector));
    if (stream) {
      if (!ReadPayload(offset, size)) {
        result = kTransport;
        break;
      }
    } else {
      for (UINT i = 0; i < size; ++i) sector[i] = sd_lab::Pattern(offset + i);
    }
    UINT actual = 0;
    const uint32_t start = micros();
    const FRESULT written = SD_WRITE(size, actual);
    ReportTransfer('w', size, actual, written, micros() - start);
    result = sd_lab::Complete(written, size, actual);
    remaining -= size;
    offset += size;
  }
  if (result == FR_OK) {
    const uint32_t start = micros();
    const FRESULT synced = SD_SYNC();
    ReportTransfer('s', 0U, 0U, synced, micros() - start);
    result = synced;
  }
  const FRESULT closed = SD_CLOSE();
  if (stream) {
    snprintf(line, sizeof line, "SD_CLOSE fr=%u",
             static_cast<unsigned>(closed));
    Emit(line);
  }
  result = sd_lab::FirstFailure(result, closed);
  if (result == FR_OK && !stream) {
    result = Verify(offset, path);
    if (result == FR_OK) expected_length = offset;
  }
  return result;
}

int PrepareVolume(char phase, Partition& volume, LBA_t& fat) {
  const DSTATUS before = disk_status(0);
  const uint32_t started = micros();
  const DSTATUS after = disk_initialize(0);
  const uint16_t divisors[]{4U, 16U, 64U, 128U};
  const uint8_t control = trace.at_cmd0.ctla;
  const uint8_t prescaler = (control & SPI_PRESC_gm) >> SPI_PRESC_gp;
  const uint32_t clock =
      (control & SPI_ENABLE_bm) != 0U
          ? F_CPU / (divisors[prescaler] >> ((control & SPI_CLK2X_bm) != 0U))
          : 0U;
  snprintf(line, sizeof line,
           "SD_INIT before=%02X after=%02X sck_hz=%lu us=%lu", before, after,
           static_cast<unsigned long>(clock),
           static_cast<unsigned long>(micros() - started));
  Emit(line);
  if (phase == 'C' || phase == 'f' || phase == 'n' || !IsReady())
    ReportTrace(phase);
  if (!IsReady()) {
    if (phase == 'f') {
      fatfs_sd_release();
      if (iw::avr128da28::ConfigureSpiRoute() ==
          iw::avr128da28::PlatformResult::kOk)
        ProbeReference('r');
    }
    return FR_NOT_READY;
  }
  if (clock != FATFS_SD_INIT_SPI_HZ) return kSequence;
  LBA_t sectors = 0;
  if (disk_ioctl(0, GET_SECTOR_COUNT, &sectors) != RES_OK || sectors == 0U)
    return FR_DISK_ERR;
  capacity = sectors;
  if (!sd_lab::FindPartition(phase == 'C' ? ReadSector : ReadTwice, sector,
                             sectors, 0U, volume))
    return kBounds;
  using namespace fota::config;
  const LBA_t raw_end = kStorageRawLba + kStorageExtent / kStorageSectorBytes;
  if (volume.start < raw_end && kStorageRawLba < volume.start + volume.count)
    return kBounds;
  const uint16_t reserved = LoadLittleEndian16(sector + 14U);
  if (LoadLittleEndian16(sector + 11U) != sizeof sector || reserved == 0U ||
      reserved >= volume.count)
    return kBounds;
  media_id = LoadLittleEndian32(
      sector + (LoadLittleEndian16(sector + 22U) == 0U ? 67U : 39U));
  fat = volume.start + reserved;
  return phase == 'C' || ReadTwice(fat, sector) ? FR_OK : FR_DISK_ERR;
}

int Mount(char phase, Partition& volume) {
  LBA_t fat = 0;
  const int ready = PrepareVolume(phase, volume, fat);
  if (ready != FR_OK) return ready;
  const uint32_t start = micros();
  const FRESULT mounted = SD_MOUNT();
  const uint32_t elapsed = micros() - start;
  snprintf(line, sizeof line, "SD_MOUNT fr=%u ready=%u us=%lu",
           static_cast<unsigned>(mounted), IsReady() ? 1U : 0U,
           static_cast<unsigned long>(elapsed));
  Emit(line);
  if (mounted != FR_OK) return mounted;
  return filesystem.volbase == volume.start && filesystem.fatbase == fat
             ? FR_OK
             : kBounds;
}

bool ApprovedVolume(Partition volume) {
  return SamePartition(volume, approved) && capacity == approved_capacity &&
         media_id == approved_id;
}

int FatFs(char phase) {
  if (phase != 'n' && phase != 'f' && !selected) return kSequence;
  if (!Start(phase, kPower)) return kSequence;
  Partition volume{};
  int result = Mount(phase, volume);
  if (phase == 'n') {
    reference_ok = selected = false;
    const bool missing = result == FR_NOT_READY && !IsReady() &&
                         trace.attempts == 1U && trace.first == 0xFFU;
    fatfs_sd_invalidate(true);
    return sd_lab::FirstFailure(missing && !IsReady() ? FR_OK : kSequence,
                                SD_UNMOUNT());
  }
  if (result == FR_OK && phase == 'f') {
    approved = volume;
    approved_capacity = capacity;
    approved_id = media_id;
    snprintf(line, sizeof line, "SD_VOLUME start=%lu sectors=%lu capacity=%lu",
             static_cast<unsigned long>(volume.start),
             static_cast<unsigned long>(volume.count),
             static_cast<unsigned long>(capacity));
    Emit(line);
    snprintf(line, sizeof line, "SD_MEDIA id=%08lX",
             static_cast<unsigned long>(media_id));
    Emit(line);
  } else if (result == FR_OK && !ApprovedVolume(volume)) {
    result = kBounds;
  }
  if (result == FR_OK && phase == 'v') result = Verify(kCampaignBytes);
  if (result == FR_OK && (phase == 'w' || phase == 't' || MatrixPhase(phase))) {
    writable = volume;
    if (phase == 'w' && expected_length == 0U) {
      result = Write(512U, true);
    } else if (phase == 't' && expected_length != 0U &&
               expected_length < kTrialBytes) {
      result = Write(512U, false);
    } else if (MatrixPhase(phase)) {
      const auto index = static_cast<unsigned>(phase - '1');
      uint32_t offset = kTrialBytes;
      for (unsigned i = 0; i < index; ++i) offset += kSizes[i];
      result =
          expected_length == offset ? Write(kSizes[index], false) : kSequence;
    } else {
      result = kSequence;
    }
    writable = {};
  }
  result = sd_lab::FirstFailure(result, SD_UNMOUNT());
  if (result == FR_OK && phase == 'w') {
    Stop(false);
    if (!Start(phase, kPower)) return kSequence;
    result = Mount(phase, volume);
    if (result == FR_OK) {
      result = ApprovedVolume(volume) ? Verify(512U) : kBounds;
    }
    result = sd_lab::FirstFailure(result, SD_UNMOUNT());
  }
  if (phase == 'f') selected = result == FR_OK;
  return result;
}

int Standalone(const char (&command)[7], uint32_t& length) {
  sd_lab::StandaloneFile experiment{};
  const bool check = command[0] == 'C';
  const sd_lab::Power power{kPower.lora, kPower.sd, !check && kPower.gnss};
  if (!sd_lab::ParseStandalone(command, experiment) || (!check && !selected) ||
      !Start(command[0], power))
    return kSequence;
  Partition volume{};
  int result = Mount(command[0], volume);
  if (result == FR_OK && !check && !ApprovedVolume(volume)) result = kBounds;
  if (result == FR_OK) {
    if (command[0] != 'V') {
      writable = volume;
      result = Write(experiment.length, true, experiment.path, true);
      writable = {};
    }
    if (result == FR_OK)
      result = Verify(experiment.length, experiment.path, command[0] != 'W');
  }
  const FRESULT unmounted = SD_UNMOUNT();
  snprintf(line, sizeof line, "SD_UNMOUNT fr=%u",
           static_cast<unsigned>(unmounted));
  Emit(line);
  if (result != FR_OK || unmounted != FR_OK) selected = false;
  length = experiment.length;
  return sd_lab::FirstFailure(result, unmounted);
}

int Command(char phase) {
  if (MatrixPhase(phase)) return FatFs(phase);
  switch (phase) {
    case 'p':
      return Start(phase, kPower) == (kPower.lora && kPower.sd) ? FR_OK
                                                                : kSequence;
    case 'L':
    case 'S':
    case 'G':
    case 'O':
      return !Start('p', {phase == 'L', phase == 'S', phase == 'G'})
                 ? FR_OK
                 : kSequence;
    case 'r':
    case 'R':
      return Reference(phase);
    case 'f':
    case 'w':
    case 't':
    case 'v':
    case 'n':
      return FatFs(phase);
    default:
      return kSequence;
  }
}

}  // namespace

void sd_lab_command(uint8_t command, uint8_t response) {
  if (command == 0U) {
    if (trace.attempts == 0U) {
      trace.at_cmd0 = Snapshot();
      trace.first = response;
    }
    ++trace.attempts;
    trace.last = response;
  }
  trace.command = command;
  trace.response = response;
}

bool sd_lab_can_write(LBA_t start, UINT count) {
  return sd_lab::Contains(writable, start, count);
}

static_assert(F_CPU == 4000000UL);

void onPreMain() { _PROTECTED_WRITE(CPUINT.CTRLA, CPUINT_IVSEL_bm); }

void setup() {
  pinMode(LORA_PIN_SD_DETECT, INPUT);
  Stop(false);
  PulseLed(75U, 75U);
  PulseLed(75U, 75U);
  delay(1700U);
  snprintf(line, sizeof line, "SDLAB_RESET flags=%02X", GPIOR0);
  Emit(line);
  Emit("SDLAB_READY f_cpu=4000000");
}

void loop() {
  digitalWrite(LORA_PIN_LED1, millis() % 1000U < 100U ? LOW : HIGH);
  debug::Service();
  if (!updi_uart_rx_poll()) return;
  const char phase = static_cast<char>(updi_uart_rx());
  char command[7]{phase};
  uint32_t length = 0U;
  int result = kSequence;
  if (phase == 'C' || phase == 'W' || phase == 'V') {
    const uint32_t started = millis();
    for (unsigned i = 1; i <= 5; ++i) {
      const int value = ReadInput(started);
      if (value < 0) break;
      command[i] = static_cast<char>(value);
    }
    result = Standalone(command, length);
    Stop(true);
    snprintf(line, sizeof line, "SD_OFF disk=%02X", disk_status(0));
    Emit(line);
  } else {
    result = Command(phase);
    Stop(phase == 'r' || phase == 'R' || phase == 'p' || phase == 'n' ||
         phase == 'L' || phase == 'S' || phase == 'G' || phase == 'O');
    length = phase == 'v' && result == FR_OK ? kCampaignBytes : expected_length;
  }
  snprintf(line, sizeof line, "SDLAB_DONE %s result=%u length=%lu drops=%u",
           command, static_cast<unsigned>(result),
           static_cast<unsigned long>(length), debug::Dropped());
  Emit(line);
}
