#pragma once
#include <stdint.h>

#include "SdModel.h"

constexpr uint8_t MSBFIRST = 1;
constexpr uint8_t SPI_MODE0 = 0;
constexpr uint8_t SPI1_SWAP_DEFAULT = 0;

struct SPISettings {
  SPISettings(unsigned long, uint8_t, uint8_t) {}
};

inline struct FakeSpi {
  unsigned bytes = 0;
  void begin() {}
  void end() {}
  bool swap(uint8_t) { return true; }
  void beginTransaction(const SPISettings&) {}
  void endTransaction() {}
  uint8_t transfer(uint8_t value) {
    ++bytes;
    return sd_model.Transfer(value);
  }
} SPI;
