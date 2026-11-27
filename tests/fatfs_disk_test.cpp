#include <Arduino.h>
#include <SPI.h>

#include <cassert>
#include <cstdint>
#include <functional>
#include <iostream>

SPIClass SPI;
static unsigned long now_ms;
static std::function<uint8_t(uint8_t)> reply;
static unsigned transfers;
unsigned long millis() { return now_ms; }
void pinMode(int, int) {}
void digitalWrite(int, int) {}
uint8_t SPIClass::transfer(uint8_t byte) {
  ++transfers;
  return reply ? reply(byte) : 0xFF;
}

#include "diskio_avr128da28.cpp"

static void reset() {
  now_ms = 0;
  transfers = 0;
  reply = {};
  disk_state = 0;
  card_type = CT_BLOCK;
}

int main() {
  reset();
  assert(wait_ready());
  assert(transfers == 1);

  reset();
  unsigned polls = 0;
  reply = [&](uint8_t) {
    now_ms = ++polls / 10;
    return polls == 4990 ? 0xFF : 0x00;
  };
  assert(wait_ready());
  assert(polls == 4990);

  reset();
  polls = 0;
  reply = [&](uint8_t) {
    now_ms = ++polls / 10;
    return 0x00;
  };
  assert(!wait_ready());
  assert(now_ms == READY_WAIT_MS);

  reset();
  polls = 0;
  reply = [&](uint8_t) {
    ++polls;
    return 0x00;
  };  // stalled millis()
  assert(!wait_ready());
  assert(polls == max_polls(READY_WAIT_MS));

  reset();
  uint8_t block[512] = {};
  assert(!read_data_block(nullptr, 512));
  assert(!read_data_block(block, 0));
  assert(!read_data_block(block, 513));
  assert(transfers == 0);

  reset();
  polls = 0;
  reply = [&](uint8_t) {
    now_ms = ++polls / 10;
    return polls == 1990 ? 0xFE : 0xFF;
  };
  assert(read_data_block(block, 1));
  assert(polls == 1993);  // token, byte, two CRC bytes

  reset();
  reply = [](uint8_t) { return 0xFD; };
  assert(!read_data_block(block, 512));
  assert(transfers == 1);

  reset();
  polls = 0;
  reply = [&](uint8_t) {
    ++polls;
    now_ms = polls / 10;
    return polls == 1990 ? 0xFE : (polls > 1990 && polls <= 2502 ? 0xA5 : 0xFF);
  };
  assert(read_data_block(block, 512));
  for (uint8_t byte : block) assert(byte == 0xA5);
  assert(transfers == 2504);

  reset();
  unsigned command_bytes = 0;
  unsigned attempts = 0;
  bool command_response = false;
  reply = [&](uint8_t byte) {
    if (command_bytes) {
      --command_bytes;
      if (!command_bytes) command_response = true;
      return 0xFF;
    }
    if (byte == 0x41) {
      command_bytes = 5;
      ++attempts;
      return 0xFF;
    }
    if (command_response) {
      command_response = false;
      now_ms = attempts / 5;
      return attempts == 4990 ? 0x00 : 0x01;
    }
    return 0xFF;
  };
  assert(wait_for_card_ready(CMD1, 0));
  assert(attempts == 4990);

  reset();
  // CMD0 gets exactly ten response polls after its six command bytes.
  assert(send_command_raw(CMD0, 0) == 0xFF);
  assert(transfers ==
         19);  // deselect + select/dummy + ready + command + ten responses

  reset();
  assert(disk_read(1, block, 0, 1) == RES_PARERR);
  assert(disk_read(0, block, 0, 0) == RES_PARERR);
  assert(disk_write(1, block, 0, 1) == RES_PARERR);
  assert(disk_write(0, block, 0, 0) == RES_PARERR);
  assert(disk_ioctl(0, GET_SECTOR_SIZE, nullptr) == RES_PARERR);

  reset();
  unsigned header = 0, payload = 0, busy = 0;
  bool response = false, data_response = false;
  reply = [&](uint8_t byte) {
    if (header) {
      --header;
      if (!header) response = true;
      return 0xFF;
    }
    if (response) {
      response = false;
      return 0x00;
    }
    if (payload) {
      --payload;
      if (!payload) data_response = true;
      return 0xFF;
    }
    if (data_response) {
      data_response = false;
      return 0x05;
    }
    if (byte == 0x58) {
      header = 5;
      return 0xFF;
    }
    if (byte == 0xFE) {
      payload = 514;
      return 0xFF;
    }
    if (payload == 0 && transfers > 520) {
      now_ms = ++busy / 10;
      return busy == 4990 ? 0xFF : 0x00;
    }
    return 0xFF;
  };
  assert(disk_write(0, block, 0, 1) == RES_OK);
  assert(busy == 4991);  // includes the final deselect clock
  std::cout << "FatFs host characterization passed\n";
}
