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
constexpr uint16_t kSamplePeriodMs = 50U;
constexpr uint16_t kReportPeriodMs = 2000U;

Sd2Card card;
uint8_t sector[512];
char line[debug::kMessageLimit];

void Emit(const char* text) {
  debug::Log("RECEIVER", text);
  debug::Service();
}

void Flush() {
  for (uint16_t i = 0U; i < 2000U; ++i) {
    debug::Service();
    delay(1);
  }
}

uint32_t Le32(const uint8_t* data) {
  return static_cast<uint32_t>(data[0]) |
         (static_cast<uint32_t>(data[1]) << 8) |
         (static_cast<uint32_t>(data[2]) << 16) |
         (static_cast<uint32_t>(data[3]) << 24);
}

void Hex(char* out, uint32_t value, uint8_t width) {
  debug::FormatHex(out, value, width);
}

uint8_t Level() { return digitalReadFast(LORA_PIN_SD_DETECT) ? 1U : 0U; }

void ReportLevels() {
  pinModeFast(LORA_PIN_SD_DETECT, INPUT_PULLUP);
  delay(kSettleMs);
  const uint8_t pulled = Level();
  pinModeFast(LORA_PIN_SD_DETECT, INPUT);
  delay(kSettleMs);
  const uint8_t floating = Level();
  pinModeFast(LORA_PIN_SD_DETECT, INPUT_PULLUP);
  strcpy(line, "SD_LEVEL pullup=0 floating=0");
  line[15] = static_cast<char>('0' + pulled);
  line[26] = static_cast<char>('0' + floating);
  Emit(line);
}

bool Power() {
  digitalWriteFast(LORA_PIN_CS, HIGH);
  pinModeFast(LORA_PIN_CS, OUTPUT);
  digitalWriteFast(LORA_PIN_SD_CS, HIGH);
  pinModeFast(LORA_PIN_SD_CS, OUTPUT);
  digitalWriteFast(LORA_PIN_SD_ENABLE, HIGH);
  pinModeFast(LORA_PIN_SD_ENABLE, OUTPUT);
  digitalWriteFast(LORA_PIN_SD_ENABLE, LOW);
  delay(50);
  return SPI.swap(LORA_SPI_ROUTE);
}

void ReportPartitions() {
  for (uint8_t index = 0U; index < kPartitions; ++index) {
    const uint8_t* entry = sector + kPartitionTable + index * kPartitionBytes;
    strcpy(line, "SD_PART 0 type=00 start=00000000 count=00000000");
    line[8] = static_cast<char>('0' + index);
    Hex(line + 15, entry[4], 2U);
    line[17] = ' ';
    Hex(line + 25, Le32(entry + 8), 8U);
    line[33] = ' ';
    Hex(line + 41, Le32(entry + 12), 8U);
    Emit(line);
  }
}

void Probe() {
  ReportLevels();
  Emit(Power() ? "SD_SPI ok" : "SD_SPI failed");
  const bool init = card.init(SPI_HALF_SPEED, LORA_PIN_SD_CS);
  Emit(init ? "SD_INIT ok" : "SD_INIT failed");
  if (!init) return;
  strcpy(line, "SD_SIZE 00000000 type=00");
  Hex(line + 8, card.cardSize(), 8U);
  Hex(line + 22, card.type(), 2U);
  Emit(line);
  const bool read = card.readBlock(0U, sector);
  Emit(read ? "SD_MBR read" : "SD_MBR unreadable");
  if (!read) return;
  strcpy(line, "SD_SIGNATURE 0000");
  Hex(line + 13, (static_cast<uint16_t>(sector[510]) << 8) | sector[511], 4U);
  Emit(line);
  ReportPartitions();
}

uint8_t last = 2U;
uint32_t last_report = 0U;

}  // namespace

void setup() {
  Emit("SDLAB_BOOT");
  Probe();
  Emit("SDLAB_DONE");
}

void loop() {
  const uint32_t now = millis();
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
