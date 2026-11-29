#include <Arduino.h>
#include <SD.h>
#include <SPI.h>
#include <avr128da28_device.h>
#include <byte_codec.h>
#include <fatfs_file.h>
#include <stdio.h>
#include <updi_uart.h>

#include "board_config.h"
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

struct Registers {
  uint8_t adir, aout, cdir, cout, ddir, dout, miso, detect, mux, ctla, ctlb;
  uint8_t clock_a, clock_b;
};

Registers Snapshot() {
  return {
      PORTA.DIR,         PORTA.OUT,
      PORTC.DIR,         PORTC.OUT,
      PORTD.DIR,         PORTD.OUT,
      PORTC.PIN1CTRL,    static_cast<uint8_t>(digitalRead(LORA_PIN_SD_DETECT)),
      PORTMUX.SPIROUTEA, SPI1.CTRLA,
      SPI1.CTRLB,        CLKCTRL.MCLKCTRLA,
      CLKCTRL.MCLKCTRLB};
}

char line[debug::kMessageLimit];
Sd2Card card;
FATFS filesystem;
FIL file;
BYTE sector[512];

struct Partition {
  LBA_t start, count;
};
Partition approved{}, writable{};
uint32_t capacity;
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

int Reference(char phase) {
  reference_ok = false;
  selected = false;
  if (!Start(phase, kPower)) return kSequence;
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

#ifdef SD_LAB_DIRECT
bool IsPresent() { return (disk_status(0) & (STA_NOINIT | STA_NODISK)) == 0; }
#define SD_MOUNT() f_mount(&filesystem, "0:", 1)
#define SD_UNMOUNT() f_mount(nullptr, "0:", 0)
#define SD_OPEN(mode) f_open(&file, kPath, mode)
#define SD_READ(size, actual) f_read(&file, sector, size, &actual)
#define SD_WRITE(size, actual) f_write(&file, sector, size, &actual)
#define SD_SEEK(offset) f_lseek(&file, offset)
#define SD_SYNC() f_sync(&file)
#define SD_CLOSE() f_close(&file)
#else
using iw::fatfs::IsPresent;
#define SD_MOUNT() iw::fatfs::Mount(filesystem)
#define SD_UNMOUNT() iw::fatfs::Unmount()
#define SD_OPEN(mode) iw::fatfs::Open(file, kPath, mode)
#define SD_READ(size, actual) iw::fatfs::Read(file, sector, size, actual)
#define SD_WRITE(size, actual) iw::fatfs::Write(file, sector, size, actual)
#define SD_SEEK(offset) iw::fatfs::Seek(file, offset)
#define SD_SYNC() iw::fatfs::Sync(file)
#define SD_CLOSE() iw::fatfs::Close(file)
#endif

bool SamePartition(Partition left, Partition right) {
  return left.start == right.start && left.count == right.count;
}

bool FatPartitionType(BYTE type) {
  return type == 0x01U || type == 0x04U || type == 0x06U || type == 0x0BU ||
         type == 0x0CU || type == 0x0EU;
}

bool MountedPartition(Partition& volume) {
  if (filesystem.volbase == 0U || disk_read(0, sector, 0, 1) != RES_OK ||
      sector[510] != 0x55U || sector[511] != 0xAAU)
    return false;

  Partition parts[4]{};
  for (uint8_t index = 0; index < 4; ++index) {
    const BYTE* entry = sector + 446U + index * 16U;
    const auto start = LoadLittleEndian32(entry + 8U);
    const auto count = LoadLittleEndian32(entry + 12U);
    if (entry[4] == 0U && start == 0U && count == 0U) continue;
    if (entry[4] == 0U || start == 0U || count == 0U || start >= capacity ||
        count > capacity - start)
      return false;
    for (uint8_t prior = 0; prior < index; ++prior) {
      const Partition part = parts[prior];
      if (part.count != 0U && start < part.start + part.count &&
          part.start < start + count)
        return false;
    }
    parts[index] = {start, count};
    if (start == filesystem.volbase && FatPartitionType(entry[4])) {
      volume = parts[index];
    }
  }
  if (volume.count == 0U || disk_read(0, sector, volume.start, 1) != RES_OK)
    return false;
  const uint16_t small = LoadLittleEndian16(sector + 19U);
  const uint32_t total = small != 0U ? small : LoadLittleEndian32(sector + 32U);
  if (total == 0U || total > volume.count) return false;
  volume.count = total;
  return true;
}

void ReportTransfer(char op, UINT requested, UINT actual, FRESULT result,
                    uint32_t elapsed) {
  snprintf(line, sizeof line, "SD_IO %c bytes=%u/%u fr=%u us=%lu", op, actual,
           requested, static_cast<unsigned>(result),
           static_cast<unsigned long>(elapsed));
  Emit(line);
}

int Verify(uint32_t length) {
  const FRESULT opened = SD_OPEN(FA_READ);
  if (opened != FR_OK) return opened;
  int result = f_size(&file) == length ? FR_OK : sd_lab::kMismatch;
  for (uint32_t offset = 0; result == FR_OK && offset < length;) {
    const UINT size = static_cast<UINT>(min(length - offset, sizeof sector));
    UINT actual = 0;
    const uint32_t start = micros();
    const FRESULT read = SD_READ(size, actual);
    const uint32_t elapsed = micros() - start;
    if (offset == 0U || read != FR_OK || actual != size) {
      ReportTransfer('r', size, actual, read, elapsed);
    }
    result = sd_lab::Complete(read, size, actual);
    if (result == FR_OK && !sd_lab::Matches(sector, offset, size)) {
      result = sd_lab::kMismatch;
    }
    offset += size;
  }
  return sd_lab::FirstFailure(result, SD_CLOSE());
}

int Write(UINT length, bool create) {
  const FRESULT opened =
      SD_OPEN(FA_WRITE | (create ? FA_CREATE_NEW : FA_OPEN_EXISTING));
  if (opened != FR_OK) return opened;
  uint32_t offset = expected_length;
  int result = f_size(&file) == offset ? SD_SEEK(offset) : sd_lab::kMismatch;
  for (UINT remaining = length; result == FR_OK && remaining != 0U;) {
    const UINT size = min(remaining, sizeof sector);
    for (UINT i = 0; i < size; ++i) sector[i] = sd_lab::Pattern(offset + i);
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
  result = sd_lab::FirstFailure(result, SD_CLOSE());
  if (result == FR_OK) result = Verify(offset);
  if (result == FR_OK) expected_length = offset;
  return result;
}

int Mount(char phase, Partition& volume) {
  const uint32_t start = micros();
  const FRESULT mounted = SD_MOUNT();
  const uint32_t elapsed = micros() - start;
  snprintf(line, sizeof line, "SD_MOUNT fr=%u present=%u us=%lu",
           static_cast<unsigned>(mounted), IsPresent() ? 1U : 0U,
           static_cast<unsigned long>(elapsed));
  Emit(line);
  if (phase == 'f' || phase == 'n' || mounted != FR_OK) ReportTrace(phase);
  if (mounted != FR_OK) return mounted;
  return MountedPartition(volume) ? FR_OK : kBounds;
}

int FatFs(char phase) {
  if (phase != 'n' && (!reference_ok || (phase != 'f' && !selected)))
    return kSequence;
  if (!Start(phase, kPower)) return kSequence;
  Partition volume{};
  int result = Mount(phase, volume);
  if (phase == 'n') {
    reference_ok = selected = false;
    const bool missing = result == FR_NOT_READY && !IsPresent() &&
                         trace.attempts == 1U && trace.first == 0xFFU;
    fatfs_sd_invalidate(true);
    return sd_lab::FirstFailure(missing && !IsPresent() ? FR_OK : kSequence,
                                SD_UNMOUNT());
  }
  if (result == FR_OK && phase == 'f') {
    approved = volume;
    snprintf(line, sizeof line, "SD_VOLUME start=%lu sectors=%lu capacity=%lu",
             static_cast<unsigned long>(volume.start),
             static_cast<unsigned long>(volume.count),
             static_cast<unsigned long>(capacity));
    Emit(line);
  } else if (result == FR_OK && !SamePartition(volume, approved)) {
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
      result = SamePartition(volume, approved) ? Verify(512U) : kBounds;
    }
    result = sd_lab::FirstFailure(result, SD_UNMOUNT());
  }
  if (phase == 'f') selected = result == FR_OK;
  return result;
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
  return writable.count != 0U && start >= writable.start &&
         start - writable.start < writable.count &&
         count <= writable.count - (start - writable.start);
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
  const int result = Command(phase);
  Stop(phase == 'r' || phase == 'R' || phase == 'p' || phase == 'n' ||
       phase == 'L' || phase == 'S' || phase == 'G' || phase == 'O');
  const uint32_t length =
      phase == 'v' && result == FR_OK ? kCampaignBytes : expected_length;
  snprintf(line, sizeof line, "SDLAB_DONE %c result=%u length=%lu drops=%u",
           phase, static_cast<unsigned>(result),
           static_cast<unsigned long>(length), debug::Dropped());
  Emit(line);
}
