#include <Arduino.h>
#include <SD.h>
#include <SPI.h>
#include <avr128da28_device.h>
#include <avr128da28_rail.h>
#include <byte_codec.h>
#include <fatfs_file.h>
#include <stdio.h>
#include <string.h>
#include <updi_uart.h>

#include "board_config.h"
#include "protocol_constants.h"
#include "receiver/app/sd_file_io.h"
#include "receiver/app/sd_roundtrip.h"
#include "sd_file_check.h"
#include "sd_power.h"
#ifdef SD_LAB_LINK
#include "sd_link.h"
#include "sender/updi_block.h"
#endif
#include "shared/debug/debug.h"

using avr128da28::ConfigureSpiRoute;
using avr128da28::RampRailOn;

namespace {

using core::LoadLittleEndian16;
using core::LoadLittleEndian32;

// The power profile comes from the exported config ([peripherals.power]). The
// LoRa rail is powered for the shared SPI bus only; the radio is never
// initialised and GNSS stays off.
static_assert(!kPowerGnss, "the SD lab keeps GNSS off");
constexpr sd_lab::Power kPower{kPowerLoRa, kPowerSd, kPowerGnss};
constexpr int kBounds = 0x82;
constexpr int kSequence = 0x83;
constexpr int kTransport = 0x84;
constexpr uint32_t kStreamWaitMs = 45000UL;
constexpr UINT kOutputBytes = 48U;
constexpr uint16_t kChargeMs = 200U;
static_assert(LORA_PIN_ENABLE == PIN_PA7 && LORA_PIN_SD_ENABLE == PIN_PD6,
              "rail enables are PA7 and PD6");
#define LORA_PORT_ENABLE PORTA
#define LORA_MASK_ENABLE PIN7_bm
#define LORA_PORT_SD_ENABLE PORTD
#define LORA_MASK_SD_ENABLE PIN6_bm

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
Partition writable{};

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
  Registers released, sd, idle;
  uint8_t levels = 0U, dir = 0U, out = 0U, ctrl[4]{};
  uint16_t charge_ms = 0U;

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
    if (on) {
      RampRailOn(LORA_PORT_ENABLE, LORA_MASK_ENABLE);
      return;
    }
    digitalWrite(LORA_PIN_ENABLE, HIGH);
    pinMode(LORA_PIN_ENABLE, OUTPUT);
  }
  void Sd(bool on) {
    if (on) {
      RampRailOn(LORA_PORT_SD_ENABLE, LORA_MASK_SD_ENABLE);
    } else {
      digitalWrite(LORA_PIN_SD_ENABLE, HIGH);
      pinMode(LORA_PIN_SD_ENABLE, OUTPUT);
    }
    sd = Snapshot();
  }
  bool Route() {
    return ConfigureSpiRoute() == avr128da28::PlatformResult::kOk;
  }
  void WaitUs(uint16_t value) { delayMicroseconds(value); }
  void WaitMs(uint16_t value) { delay(value); }
  void CheckLoRaLiveness() {
    for (uint8_t pulse = 0U; pulse < 8U; ++pulse) PulseLed(250U, 250U);
  }
  // Unpowered radio: its pins stay released inputs, so only SD CS is held.
  void IdleBus(bool radio) {
    digitalWrite(LORA_PIN_SD_CS, HIGH);
    pinMode(LORA_PIN_SD_CS, OUTPUT);
    if (radio) {
      digitalWrite(LORA_PIN_CS, HIGH);
      digitalWrite(LORA_PIN_MOSI, HIGH);
      digitalWrite(LORA_PIN_SCK, HIGH);
      pinMode(LORA_PIN_CS, OUTPUT);
      pinMode(LORA_PIN_MOSI, OUTPUT);
      pinMode(LORA_PIN_SCK, OUTPUT);
    }
    idle = Snapshot();
  }
  // MOSI, MISO and SCK are the only lines shared with the unpowered radio. With
  // the weak internal pull-up on (input, not inverted, input buffer enabled)
  // each must read high. A line held low is clamped, and driving SPI into it
  // would back-feed the module. Radio CS, RST, IRQ and DIO1 are not SD signals.
  bool SharedBusSafe() {
    static_assert(LORA_PIN_MOSI == PIN_PC0 && LORA_PIN_MISO == PIN_PC1 &&
                      LORA_PIN_SCK == PIN_PC2 && LORA_PIN_SD_CS == PIN_PC3,
                  "SPI1 default route is PC0 MOSI, PC1 MISO, PC2 SCK, PC3 SS");
    for (uint8_t i = 0U; i < 3U; ++i) (&PORTC.PIN0CTRL)[i] = PORT_PULLUPEN_bm;
    for (charge_ms = 0U; charge_ms < kChargeMs; ++charge_ms) {
      levels = PORTC.IN & 0x07U;
      if (levels == 0x07U) break;
      delay(1U);
    }
    dir = PORTC.DIR;
    out = PORTC.OUT;
    for (uint8_t i = 0U; i < 4U; ++i) ctrl[i] = (&PORTC.PIN0CTRL)[i];
    for (uint8_t i = 0U; i < 3U; ++i) (&PORTC.PIN0CTRL)[i] = 0U;
    return levels == 0x07U;
  }
};

bool Start(char phase, sd_lab::Power power) {
  trace = {};
  Pins pins{};
  const auto state = sd_lab::Start(pins, power);
  if (!power.lora && power.sd) {
    snprintf(line, sizeof line,
             "SD_GATE in=%02X dir=%02X out=%02X ctrl=%02X,%02X,%02X,%02X ms=%u",
             pins.levels, pins.dir, pins.out, pins.ctrl[0], pins.ctrl[1],
             pins.ctrl[2], pins.ctrl[3], pins.charge_ms);
    Emit(line);
  }
  if (phase == 'p' || phase == 'n' || state != sd_lab::Bus::kReady) {
    snprintf(line, sizeof line, "SD_POWER %c lora=%u sd=%u gnss=%u bus=%u",
             phase, power.lora ? 1U : 0U, power.sd ? 1U : 0U,
             power.gnss ? 1U : 0U, static_cast<unsigned>(state));
    Emit(line);
    ReportRegisters("released", pins.released);
    if (state != sd_lab::Bus::kRouteFailed) {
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
using fatfs::IsReady;
#define SD_MOUNT() fatfs::Mount(filesystem)
#define SD_UNMOUNT() fatfs::Unmount()
#define SD_OPEN(path, mode) fatfs::Open(file, path, mode)
#define SD_READ(size, actual) fatfs::Read(file, sector, size, actual)
#define SD_WRITE(size, actual) fatfs::Write(file, sector, size, actual)
#define SD_SEEK(offset) fatfs::Seek(file, offset)
#define SD_SYNC() fatfs::Sync(file)
#define SD_CLOSE() fatfs::Close(file)
#endif

bool ReadSector(LBA_t lba, BYTE* data) {
  return disk_read(0, data, lba, 1) == RES_OK;
}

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

// Reopens the file read-only and streams every byte to the host for compare.
int Verify(uint32_t length, const char* path) {
  const FRESULT opened = SD_OPEN(path, FA_READ);
  if (opened != FR_OK) return opened;
  int result = f_size(&file) == length ? FR_OK : sd_lab::kMismatch;
  for (uint32_t offset = 0; result == FR_OK && offset < length;) {
    const UINT size = static_cast<UINT>(min(length - offset, kOutputBytes));
    UINT actual = 0;
    const FRESULT read = SD_READ(size, actual);
    result = sd_lab::Complete(read, size, actual);
    if (result == FR_OK && !SendPayload(offset, size)) result = kTransport;
    offset += size;
  }
  if (result == FR_OK) {
    UINT actual = 0;
    const FRESULT tail = SD_READ(1U, actual);
    result = sd_lab::Complete(tail, 0U, actual);
  }
  return sd_lab::FirstFailure(result, SD_CLOSE());
}

// Streams host bytes into the file, 512 bytes (one sector) at a time.
int Write(uint32_t length, const char* path) {
  const FRESULT opened = SD_OPEN(path, FA_WRITE | FA_CREATE_ALWAYS);
  if (opened != FR_OK) return opened;
  int result = FR_OK;
  for (uint32_t offset = 0; result == FR_OK && offset < length;) {
    const UINT size = static_cast<UINT>(min(length - offset, sizeof sector));
    UINT actual = 0;
    if (!ReadPayload(offset, size)) {
      result = kTransport;
    } else {
      const FRESULT written = SD_WRITE(size, actual);
      result = sd_lab::Complete(written, size, actual);
    }
    offset += size;
  }
  if (result == FR_OK) result = SD_SYNC();
  return sd_lab::FirstFailure(result, SD_CLOSE());
}

int PrepareVolume(Partition& volume, LBA_t& fat) {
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
  ReportTrace('C');
  if (!IsReady()) return FR_NOT_READY;
  if (clock != FATFS_SD_INIT_SPI_HZ) return kSequence;
  LBA_t sectors = 0;
  if (disk_ioctl(0, GET_SECTOR_COUNT, &sectors) != RES_OK || sectors == 0U)
    return FR_DISK_ERR;
  if (!sd_lab::FindPartition(ReadSector, sector, sectors, 0U, volume))
    return kBounds;
  using namespace fota::config;
  const LBA_t raw_end = kStorageRawLba + kStorageExtent / kStorageSectorBytes;
  if (volume.start < raw_end && kStorageRawLba < volume.start + volume.count)
    return kBounds;
  const uint16_t reserved = LoadLittleEndian16(sector + 14U);
  if (LoadLittleEndian16(sector + 11U) != sizeof sector || reserved == 0U ||
      reserved >= volume.count)
    return kBounds;
  fat = volume.start + reserved;
  return FR_OK;
}

int Mount(Partition& volume) {
  LBA_t fat = 0;
  const int ready = PrepareVolume(volume, fat);
  if (ready != FR_OK) return ready;
  const uint32_t start = micros();
  const FRESULT mounted = SD_MOUNT();
  snprintf(line, sizeof line, "SD_MOUNT fr=%u ready=%u us=%lu",
           static_cast<unsigned>(mounted), IsReady() ? 1U : 0U,
           static_cast<unsigned long>(micros() - start));
  Emit(line);
  if (mounted != FR_OK) return mounted;
  return filesystem.volbase == volume.start && filesystem.fatbase == fat
             ? FR_OK
             : kBounds;
}

int Standalone(const char (&command)[3], uint32_t& length) {
  sd_lab::StandaloneFile experiment{};
  if (!sd_lab::ParseStandalone(command, experiment) || !Start('C', kPower))
    return kSequence;
  length = experiment.length;
  Partition volume{};
  int result = Mount(volume);
  if (result == FR_OK) {
    writable = volume;  // diskio refuses writes outside the mounted FAT volume
    result = Write(experiment.length, experiment.path);
    writable = {};
    if (result == FR_OK) result = Verify(experiment.length, experiment.path);
  }
  const FRESULT unmounted = SD_UNMOUNT();
  snprintf(line, sizeof line, "SD_UNMOUNT fr=%u",
           static_cast<unsigned>(unmounted));
  Emit(line);
  return sd_lab::FirstFailure(result, unmounted);
}

constexpr uint32_t kSelfBytes = 2048U;
constexpr char kSelfPath[] = "SELFTEST.TXT";

// Application-style check: the firmware creates the file, writes a pattern,
// reopens it and compares every byte itself (no host data path).
int SelfWrite(uint32_t& written) {
  const FRESULT opened = SD_OPEN(kSelfPath, FA_WRITE | FA_CREATE_ALWAYS);
  if (opened != FR_OK) return opened;
  int result = FR_OK;
  for (uint32_t offset = 0U; result == FR_OK && offset < kSelfBytes;
       offset += sizeof sector) {
    for (UINT i = 0U; i < sizeof sector; ++i)
      sector[i] = sd_lab::Pattern(offset + i);
    UINT actual = 0U;
    const FRESULT status = SD_WRITE(sizeof sector, actual);
    result = sd_lab::Complete(status, sizeof sector, actual);
    written += actual;
  }
  if (result == FR_OK) result = SD_SYNC();
  return sd_lab::FirstFailure(result, SD_CLOSE());
}

int SelfRead(uint32_t& read, uint32_t& bad) {
  const FRESULT opened = SD_OPEN(kSelfPath, FA_READ);
  if (opened != FR_OK) return opened;
  int result = f_size(&file) == kSelfBytes ? FR_OK : sd_lab::kMismatch;
  for (uint32_t offset = 0U; result == FR_OK && offset < kSelfBytes;
       offset += sizeof sector) {
    UINT actual = 0U;
    const FRESULT status = SD_READ(sizeof sector, actual);
    result = sd_lab::Complete(status, sizeof sector, actual);
    read += actual;
    for (UINT i = 0U; i < actual; ++i)
      if (sector[i] != sd_lab::Pattern(offset + i)) ++bad;
  }
  return sd_lab::FirstFailure(result, SD_CLOSE());
}

int SelfTest() {
  if (!Start('T', kPower)) return kSequence;
  Partition volume{};
  uint32_t written = 0U, read = 0U, bad = 0U;
  int result = Mount(volume);
  if (result == FR_OK) {
    writable = volume;  // diskio refuses writes outside the mounted FAT volume
    result = SelfWrite(written);
    writable = {};
    if (result == FR_OK) result = SelfRead(read, bad);
  }
  const FRESULT unmounted = SD_UNMOUNT();
  snprintf(line, sizeof line,
           "SD_SELF %s fr=%d written=%lu read=%lu mismatches=%lu unmount=%u",
           kSelfPath, result, static_cast<unsigned long>(written),
           static_cast<unsigned long>(read), static_cast<unsigned long>(bad),
           static_cast<unsigned>(unmounted));
  Emit(line);
  if (result == FR_OK && bad != 0U) result = sd_lab::kMismatch;
  return sd_lab::FirstFailure(result, unmounted);
}

// The Receiver application's own SD path (Sd2Card + SdFile + fota::RoundTrip),
// identical to fota_app's CheckSdFile, on the same rails and SPI route.
int AppPathTest() {
  if (!Start('T', kPower)) return kSequence;
  SPI.end();
  const bool routed = SPI.swap(LORA_SPI_ROUTE);
  SdVolume volume;
  SdFile root;
  uint8_t buffer[512];
  fota::RoundTripResult result{};
  const bool ready = routed && card.init(SPI_HALF_SPEED, LORA_PIN_SD_CS) &&
                     volume.init(card, 1U) && root.openRoot(volume);
  if (ready) {
    fota::SdFileIo io(root);
    result = fota::RoundTrip(io, buffer, sizeof buffer, kSelfBytes);
    root.close();
  }
  snprintf(
      line, sizeof line,
      "SD_APP routed=%u ready=%u ok=%u written=%lu read=%lu mismatches=%lu",
      routed ? 1U : 0U, ready ? 1U : 0U, result.ok ? 1U : 0U,
      static_cast<unsigned long>(result.written),
      static_cast<unsigned long>(result.read),
      static_cast<unsigned long>(result.mismatches));
  Emit(line);
  return result.ok ? FR_OK : kSequence;
}

#ifdef SD_LAB_LINK
// Raw sector service for the host over the SRAM mailbox: the card is brought up
// with the same rails, SPI route and diskio as the FatFs checks, and writes are
// confined by diskio to the window the host armed.
struct LinkDisk {
  LBA_t sectors = 0;
  uint32_t Sectors() const { return static_cast<uint32_t>(sectors); }
  bool Read(uint32_t lba, uint8_t* out) { return disk_read(0, out, lba, 1) == RES_OK; }
  bool Write(uint32_t lba, const uint8_t* in) { return disk_write(0, in, lba, 1) == RES_OK; }
  void Allow(uint32_t start, uint32_t count) { writable = {start, count}; }
  // Last SD command, its R1 response and the driver status, for failure reports.
  uint32_t Detail() const {
    return (static_cast<uint32_t>(trace.command) << 16U) |
           (static_cast<uint32_t>(trace.response) << 8U) | disk_status(0);
  }
};

fota::UpdiBlock mailbox;
LinkDisk link_disk;
sd_lab::SdLink<fota::UpdiBlock, LinkDisk> link{mailbox, link_disk, sector};

void LinkOpen() {
  mailbox.Init();
  const uintptr_t address = reinterpret_cast<uintptr_t>(&mailbox.mailbox());
  GPIOR0 = static_cast<uint8_t>(address & 0xFFU);
  GPIOR1 = static_cast<uint8_t>(address >> 8U);
  if (!Start('T', kPower)) return link.Error("power");
  if ((disk_initialize(0) & STA_NOINIT) != 0U) return link.Error("init");
  if (disk_ioctl(0, GET_SECTOR_COUNT, &link_disk.sectors) != RES_OK || link_disk.sectors == 0U)
    return link.Error("size");
  link.Announce();
}
#endif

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
#ifdef SD_LAB_LINK
  LinkOpen();
#endif
}

void loop() {
  digitalWrite(LORA_PIN_LED1, millis() % 1000U < 100U ? LOW : HIGH);
  debug::Service();
#ifdef SD_LAB_LINK
  link.Service();
  return;
#endif
  if (!updi_uart_rx_poll()) return;
  const char phase = static_cast<char>(updi_uart_rx());
  char command[3]{phase};
  uint32_t length = 0U;
  int result = kSequence;
#ifdef SD_LAB_APP_ONLY
  if (phase == 'S') {
    result = AppPathTest();
    Stop(true);
  }
#else
  if (phase == 'C') {
    const int id = ReadInput(millis());
    if (id >= 0) command[1] = static_cast<char>(id);
    result = Standalone(command, length);
    Stop(true);
    snprintf(line, sizeof line, "SD_OFF disk=%02X", disk_status(0));
    Emit(line);
  } else if (phase == 'S') {
    result = SelfTest();
    Stop(true);
    if (result == FR_OK) {
      result = AppPathTest();
      Stop(true);
    }
  }
#endif
  snprintf(line, sizeof line, "SDLAB_DONE %s result=%u length=%lu drops=%u",
           command, static_cast<unsigned>(result),
           static_cast<unsigned long>(length), debug::Dropped());
  Emit(line);
}
