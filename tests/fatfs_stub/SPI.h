#pragma once
#include <stdint.h>

#define MSBFIRST 1
#define SPI_MODE0 0
#define SPI1_SWAP_DEFAULT 1

struct SPISettings {
  SPISettings(unsigned long, int, int) {}
};

struct SPIClass {
  uint8_t transfer(uint8_t);
  void begin() {}
  void end() {}
  bool swap(int) { return true; }
  void beginTransaction(const SPISettings&) {}
  void endTransaction() {}
};

extern SPIClass SPI;
