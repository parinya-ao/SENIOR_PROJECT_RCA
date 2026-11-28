#include "fake_eeprom.h"

#include <string.h>

#include "avr128da28_eeprom.h"

namespace fake_eeprom {

uint8_t bytes[kSize];
size_t write_budget = SIZE_MAX;
size_t bytes_written = 0U;

void Reset() {
  memset(bytes, 0xFF, sizeof bytes);
  write_budget = SIZE_MAX;
  bytes_written = 0U;
}

}  // namespace fake_eeprom

namespace iw::avr128da28 {

PlatformResult ReadEeprom(uint16_t offset, uint8_t* destination,
                          uint16_t length) noexcept {
  if ((destination == nullptr) ||
      (static_cast<size_t>(offset) + length > fake_eeprom::kSize)) {
    return PlatformResult::kInvalidArgument;
  }
  memcpy(destination, &fake_eeprom::bytes[offset], length);
  return PlatformResult::kOk;
}

PlatformResult WriteEepromVerified(uint16_t offset, const uint8_t* source,
                                   uint16_t length) noexcept {
  if ((source == nullptr) ||
      (static_cast<size_t>(offset) + length > fake_eeprom::kSize)) {
    return PlatformResult::kInvalidArgument;
  }
  for (uint16_t index = 0U; index < length; ++index) {
    if (fake_eeprom::write_budget == 0U) {
      return PlatformResult::kHardwareError;
    }
    --fake_eeprom::write_budget;
    ++fake_eeprom::bytes_written;
    fake_eeprom::bytes[offset + index] = source[index];
  }
  return PlatformResult::kOk;
}

}  // namespace iw::avr128da28
