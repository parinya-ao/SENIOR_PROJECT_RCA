#include <Arduino.h>
#include <SD.h>
#include <SPI.h>
#include <raw-storage.h>
#include <stdint.h>
#include <string.h>

#include "board_config.h"
#include "shared/debug/debug.h"

namespace {

constexpr uint8_t kPartitionTable = 446U;
constexpr uint8_t kPartitionBytes = 16U;
constexpr uint8_t kPartitions = 4U;
constexpr uint16_t kSettleMs = 20U;
constexpr uint16_t kOffMs = 300U;
constexpr uint16_t kSamplePeriodMs = 50U;
constexpr uint16_t kReportPeriodMs = 2000U;
constexpr uint16_t kBlinkPeriodMs = 1000U;

Sd2Card card;
uint8_t sector[512];
char line[debug::kMessageLimit];

void Emit(const char* text) {
  debug::Log("RECEIVER", text);
  debug::Service();
}

uint32_t Le32(const uint8_t* data) {
  return static_cast<uint32_t>(data[0]) |
         (static_cast<uint32_t>(data[1]) << 8) |
         (static_cast<uint32_t>(data[2]) << 16) |
         (static_cast<uint32_t>(data[3]) << 24);
}

char* Put(char* out, const char* text) {
  while (*text != '\0') *out++ = *text++;
  *out = '\0';
  return out;
}

char* PutHex(char* out, uint32_t value, uint8_t width) {
  debug::FormatHex(out, value, width);
  return out + width;
}

char* PutBit(char* out, bool value) {
  *out++ = value ? '1' : '0';
  *out = '\0';
  return out;
}

uint8_t Level() { return digitalReadFast(LORA_PIN_SD_DETECT) ? 1U : 0U; }

void ReportLevels() {
  pinModeFast(LORA_PIN_SD_DETECT, INPUT_PULLUP);
  delay(kSettleMs);
  const bool pulled = Level() != 0U;
  pinModeFast(LORA_PIN_SD_DETECT, INPUT);
  delay(kSettleMs);
  const bool floating = Level() != 0U;
  pinModeFast(LORA_PIN_SD_DETECT, INPUT_PULLUP);
  char* out = Put(line, "SD_LEVEL pullup=");
  out = PutBit(out, pulled);
  out = Put(out, " floating=");
  PutBit(out, floating);
  Emit(line);
}

void PowerOff() {
  digitalWriteFast(LORA_PIN_SD_ENABLE, HIGH);
  pinModeFast(LORA_PIN_SD_ENABLE, OUTPUT);
  delay(kOffMs);
  SPI.end();
}

bool PowerReference(uint16_t settle_ms) {
  pinModeFast(LORA_PIN_SD_ENABLE, OUTPUT);
  digitalWriteFast(LORA_PIN_SD_ENABLE, LOW);
  pinModeFast(LORA_PIN_SD_CS, OUTPUT);
  digitalWriteFast(LORA_PIN_SD_CS, HIGH);
  const bool routed = SPI.swap(LORA_SPI_ROUTE);
  delay(settle_ms);
  return routed;
}

bool PowerProduction(uint16_t settle_ms) {
  digitalWriteFast(LORA_PIN_CS, HIGH);
  pinModeFast(LORA_PIN_CS, OUTPUT);
  digitalWriteFast(LORA_PIN_SD_CS, HIGH);
  pinModeFast(LORA_PIN_SD_CS, OUTPUT);
  digitalWriteFast(LORA_PIN_SD_ENABLE, HIGH);
  pinModeFast(LORA_PIN_SD_ENABLE, OUTPUT);
  digitalWriteFast(LORA_PIN_SD_ENABLE, LOW);
  delay(settle_ms);
  return SPI.swap(LORA_SPI_ROUTE);
}

bool Attempt(char tag, bool reference, uint16_t settle_ms) {
  PowerOff();
  const bool routed =
      reference ? PowerReference(settle_ms) : PowerProduction(settle_ms);
  const bool init = card.init(SPI_HALF_SPEED, LORA_PIN_SD_CS);
  char* out = Put(line, "SD_AB v=");
  *out++ = tag;
  out = Put(out, " settle=");
  out = PutHex(out, settle_ms, 4U);
  out = Put(out, " route=");
  out = PutBit(out, routed);
  out = Put(out, " init=");
  out = PutBit(out, init);
  out = Put(out, " code=");
  PutHex(out, card.errorCode(), 2U);
  Emit(line);
  return init;
}

void ReportPartitions() {
  for (uint8_t index = 0U; index < kPartitions; ++index) {
    const uint8_t* entry = sector + kPartitionTable + index * kPartitionBytes;
    char* out = Put(line, "SD_PART ");
    out = PutHex(out, index, 1U);
    out = Put(out, " type=");
    out = PutHex(out, entry[4], 2U);
    out = Put(out, " start=");
    out = PutHex(out, Le32(entry + 8), 8U);
    out = Put(out, " count=");
    PutHex(out, Le32(entry + 12), 8U);
    Emit(line);
  }
}

uint8_t Exchange(uint8_t command, uint32_t argument, uint8_t crc) {
  digitalWriteFast(LORA_PIN_SD_CS, LOW);
  SPI.transfer(0x40U | command);
  for (int8_t shift = 24; shift >= 0; shift -= 8) {
    SPI.transfer(static_cast<uint8_t>(argument >> shift));
  }
  SPI.transfer(crc);
  uint8_t response = 0xFFU;
  for (uint8_t poll = 0U; (poll < 16U) && (response == 0xFFU); ++poll) {
    response = SPI.transfer(0xFFU);
  }
  digitalWriteFast(LORA_PIN_SD_CS, HIGH);
  SPI.transfer(0xFFU);
  return response;
}

void ReportRegisters() {
  char* out = Put(line, "SD_REG ctla=");
  out = PutHex(out, SPI1.CTRLA, 2U);
  out = Put(out, " ctlb=");
  out = PutHex(out, SPI1.CTRLB, 2U);
  out = Put(out, " mux=");
  out = PutHex(out, PORTMUX.SPIROUTEA, 2U);
  out = Put(out, " cdir=");
  out = PutHex(out, PORTC.DIR, 2U);
  out = Put(out, " cout=");
  out = PutHex(out, PORTC.OUT, 2U);
  out = Put(out, " ddir=");
  out = PutHex(out, PORTD.DIR, 2U);
  out = Put(out, " dout=");
  PutHex(out, PORTD.OUT, 2U);
  Emit(line);
}

void ReportRaw() {
  SPI.begin();
  SPI.beginTransaction(SPISettings(100000, MSBFIRST, SPI_MODE0));
  digitalWriteFast(LORA_PIN_SD_CS, HIGH);
  for (uint8_t i = 0U; i < 20U; ++i) SPI.transfer(0xFFU);
  ReportRegisters();
  char* out = Put(line, "SD_RAW cmd0=");
  out = PutHex(out, Exchange(0U, 0U, 0x95U), 2U);
  out = Put(out, " cmd8=");
  out = PutHex(out, Exchange(8U, 0x1AAU, 0x87U), 2U);
  out = Put(out, " cmd55=");
  out = PutHex(out, Exchange(55U, 0U, 0x65U), 2U);
  out = Put(out, " acmd41=");
  out = PutHex(out, Exchange(41U, 0x40000000UL, 0x77U), 2U);
  out = Put(out, " cmd58=");
  out = PutHex(out, Exchange(58U, 0U, 0xFDU), 2U);
  out = Put(out, " miso=");
  PutBit(out, digitalReadFast(LORA_PIN_MISO) != 0U);
  Emit(line);
  SPI.endTransaction();
}

void ReportError() {
  char* out = Put(line, "SD_ERR code=");
  out = PutHex(out, card.errorCode(), 2U);
  out = Put(out, " data=");
  PutHex(out, card.errorData(), 2U);
  Emit(line);
  ReportRaw();
}

void Probe() {
  ReportLevels();
  const bool init = Attempt('R', true, 100U) || Attempt('P', false, 50U) ||
                    Attempt('L', true, 500U);
  Emit(init ? "SD_INIT ok" : "SD_INIT failed");
  if (!init) {
    ReportError();
    return;
  }
  char* size = Put(line, "SD_SIZE ");
  size = PutHex(size, card.cardSize(), 8U);
  size = Put(size, " type=");
  PutHex(size, card.type(), 2U);
  Emit(line);
  const bool read = card.readBlock(0U, sector);
  Emit(read ? "SD_MBR read" : "SD_MBR unreadable");
  if (!read) return;
  char* signature = Put(line, "SD_SIGNATURE ");
  PutHex(signature, (static_cast<uint16_t>(sector[510]) << 8) | sector[511], 4U);
  Emit(line);
  ReportPartitions();
}

uint8_t last = 2U;
uint32_t last_report = 0U;
uint32_t last_blink = 0U;
bool led_on = false;

void Blink(uint32_t now) {
  if (now - last_blink < kBlinkPeriodMs) return;
  last_blink = now;
  led_on = !led_on;
  digitalWriteFast(LORA_PIN_LED1, led_on ? LOW : HIGH);
}

}  // namespace

void onPreMain() { _PROTECTED_WRITE(CPUINT.CTRLA, CPUINT_IVSEL_bm); }

void setup() {
  digitalWriteFast(LORA_PIN_LED1, HIGH);
  pinModeFast(LORA_PIN_LED1, OUTPUT);
  Emit("SDLAB_BOOT");
  Probe();
  Emit("SDLAB_DONE");
}

void loop() {
  const uint32_t now = millis();
  Blink(now);
  const uint8_t level = Level();
  if (level != last || now - last_report >= kReportPeriodMs) {
    strcpy(line, "SD_DETECT level=0");
    line[16] = static_cast<char>('0' + level);
    Emit(line);
    last = level;
    last_report = now;
  }
  delay(kSamplePeriodMs);
  debug::Service();
}
