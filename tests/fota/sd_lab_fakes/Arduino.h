#pragma once
#include <stdint.h>

#include "SdModel.h"

constexpr uint8_t PIN_PC3 = 3;
constexpr uint8_t LOW = 0;
constexpr uint8_t HIGH = 1;
constexpr uint8_t INPUT = 0;
constexpr uint8_t OUTPUT = 1;
inline void digitalWrite(uint8_t pin, uint8_t level) {
  if (pin == PIN_PC3) sd_model.Cs(level == LOW);
}
inline void pinMode(uint8_t, uint8_t) {}
inline unsigned long millis() { return sd_model.transfers / 250UL; }
