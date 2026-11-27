/**
 * @file
 * @brief Logging service on SD card
 *
 * Definitions for logging messages on an SD card.
 *
 * @author Chaiporn Jaikaeo <chaiporn.j@ku.ac.th>
 *
 */

#include "logger.h"

#include <stdio.h>
#include <string.h>

#define LOGGER_LOAD_ATTEMPTS 3

bool Logger::_save_cursor(uint64_t cursor) {
  return _raw.write(_start_block * 512,
                    reinterpret_cast<const uint8_t*>(&cursor), sizeof cursor);
}

bool Logger::_initialize_empty() {
  return _save_cursor(0) &&
         _raw.write(_start_block * 512 + 512 - LOGGER_MAGIC_LENGTH,
                    reinterpret_cast<const uint8_t*>(LOGGER_MAGIC_STRING),
                    LOGGER_MAGIC_LENGTH);
}

bool Logger::_load_cursor() {
  uint8_t magic[LOGGER_MAGIC_LENGTH];
  bool readable = false;
  for (uint8_t attempt = 0; attempt < LOGGER_LOAD_ATTEMPTS; ++attempt) {
    if (_raw.read(_start_block * 512 + 512 - LOGGER_MAGIC_LENGTH, magic,
                  sizeof magic)) {
      readable = true;
      if (memcmp(magic, LOGGER_MAGIC_STRING, sizeof magic) == 0) {
        return _raw.read(_start_block * 512,
                         reinterpret_cast<uint8_t*>(&_cursor),
                         sizeof _cursor) &&
               _cursor <= _capacity;
      }
    }
    delay(500);
  }
  return readable && _initialize_empty();
}

bool Logger::setup(uint32_t start_block, uint32_t capacity, bool overwrite) {
  _start_block = LOGGER_INVALID_VALUE;
  _cursor = _capacity = 0;
  if (capacity <= 1 || capacity - 1 > UINT32_MAX - start_block) return false;
  _start_block = start_block;
  _capacity = static_cast<uint64_t>(capacity - 1) * 512;
  if (overwrite ? _initialize_empty() : _load_cursor()) return true;
  _start_block = LOGGER_INVALID_VALUE;
  return false;
}

void Logger::writeraw(const char* buf, uint16_t len) {
  if (_start_block == LOGGER_INVALID_VALUE || !buf || len == 0 ||
      len >= _capacity - _cursor) {
    return;
  }
  const uint64_t next = _cursor + len;
  if (_raw.write(_sd_position(), reinterpret_cast<const uint8_t*>(buf), len) &&
      _save_cursor(next)) {
    _cursor = next;
  }
}

/*************************************
 *
 */
void Logger::printf(const char* fmt, ...) {
  if (_start_block == LOGGER_INVALID_VALUE || !fmt) return;

  char buf[MAX_MSG_LEN];
  va_list args;
  va_start(args, fmt);
  const int result = vsnprintf(buf, sizeof buf, fmt, args);
  va_end(args);
  if (result > 0) writeraw(buf, static_cast<uint16_t>(strlen(buf)));
}
