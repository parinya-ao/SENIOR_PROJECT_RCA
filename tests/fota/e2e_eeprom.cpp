#include "e2e_eeprom.h"

#include <string.h>

#include "avr128da28_eeprom.h"

namespace e2e_eeprom {

uint8_t banks[2][kSize];
int selected = 0;

void Reset() {
  memset(banks, 0xFF, sizeof banks);
  selected = 0;
}

void Select(int bank) { selected = bank; }

}  // namespace e2e_eeprom

namespace iw::avr128da28 {

PlatformResult ReadEeprom(uint16_t offset, uint8_t* destination,
                          uint16_t length) noexcept {
  if ((destination == nullptr) ||
      (static_cast<size_t>(offset) + length > e2e_eeprom::kSize)) {
    return PlatformResult::kInvalidArgument;
  }
  memcpy(destination, &e2e_eeprom::banks[e2e_eeprom::selected][offset], length);
  return PlatformResult::kOk;
}

PlatformResult WriteEepromVerified(uint16_t offset, const uint8_t* source,
                                   uint16_t length) noexcept {
  if ((source == nullptr) ||
      (static_cast<size_t>(offset) + length > e2e_eeprom::kSize)) {
    return PlatformResult::kInvalidArgument;
  }
  memcpy(&e2e_eeprom::banks[e2e_eeprom::selected][offset], source, length);
  return PlatformResult::kOk;
}

}  // namespace iw::avr128da28
