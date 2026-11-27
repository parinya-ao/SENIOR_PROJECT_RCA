/**
 * @file
 * @brief Circular storage on SD card
 *
 * Definitions for creating and maintaining circular buffers on an SD card.
 *
 * @author Chaiporn Jaikaeo <chaiporn.j@ku.ac.th>
 *
 */
#ifndef SENIOR_PROJECT_RCA_STABLE_LIB_SD_STORAGE_SD_STORAGE_H_
#define SENIOR_PROJECT_RCA_STABLE_LIB_SD_STORAGE_SD_STORAGE_H_

#include <SD.h>
#include <SPI.h>
#include <stdint.h>
#include <string.h>

#include "raw-storage.h"

#ifdef DEBUG_STORAGE
#define STORAGE_DEBUG_PRINT DEBUG_PRINT
#define STORAGE_DEBUG_PRINTLN DEBUG_PRINTLN
#define STORAGE_DEBUG_PRINTF DEBUG_PRINTF
#else
#define STORAGE_DEBUG_PRINT(x)
#define STORAGE_DEBUG_PRINTLN(x)
#define STORAGE_DEBUG_PRINTF(...)
#endif

#define MAGIC_STRING "CATTRACK"
#define MAGIC_LENGTH (sizeof(MAGIC_STRING) - 1)

#define STORAGE_INVALID_BLOCK 0xFFFFFFFFFFFFFFFF
#define STORAGE_LOAD_ATTEMPTS 3

template <class T>
class Storage {
  static_assert(sizeof(T) <= 512, "Storage records must fit in one sector");

 public:
  // Stores fixed-size T objects as raw bytes; T must be trivially copyable and
  // keep a stable layout for as long as records remain on the card.
  /******************************************************************
   * Construct a circular storage
   *
   * The circular storage is NOT ready for use until setup() is called
   */
  Storage(Sd2Card& card) : _raw(card) {}

  /******************************************************************
   * Start at a 512-byte sector. `capacity` includes one metadata sector; each
   * remaining sector stores one record. `overwrite` clears existing records.
   *
   * @return true after metadata is loaded or initialized successfully.
   */
  bool setup(uint64_t start_block, uint64_t capacity, bool overwrite);

  /******************************************************************
   * Return the maximum capacity (in #records) of the circular buffer
   */
  uint64_t capacity() const { return _capacity; }

  /******************************************************************
   * Check if the circular buffer is empty
   * @return true if the buffer is empty; false otherwise
   */
  bool empty() const { return _used == 0; }

  /******************************************************************
   * Check if the circular buffer is full
   * @return true if the buffer is full; false otherwise
   */
  bool full() const { return _used == _capacity; }

  /******************************************************************
   * Return the number of free records left in the buffer
   */
  uint64_t free() const { return _capacity - _used; }

  /******************************************************************
   * Return the number of records stored in the buffer
   */
  uint64_t count() const { return _used; }

  /******************************************************************
   * Push a new data item into the storage
   * @return true if successful (i.e., the storage is available); false
   * otherwise
   */
  bool push(const T& data);

  /******************************************************************
   * Remove the earliest data item from the storage
   * @return true if successful (i.e., the storage is not empty); false
   * otherwise
   */
  bool pop();

  /******************************************************************
   * Retrieve the data item at the specified index without popping it out
   */
  bool peek(T* data, uint64_t index);

  /******************************************************************
   * Retrieve the earliest data item without popping it out
   */
  bool top(T* data) { return peek(data, 0); }

  /******************************************************************
   * Remove all items from the storage
   */
  void clear();

 private:
  RawStorage _raw;  ///< interface to raw-SD
  uint64_t _start_block =
      STORAGE_INVALID_BLOCK;  ///< first block on SD to store data
  uint64_t _capacity = 0;     ///< maximum number of records
  uint64_t _first = 0;        ///< index of the first used slot
  uint64_t _used = 0;         ///< number of used items

  // compute byte position for the specified slot index
  uint64_t _position(uint64_t index) {
    return (index + _start_block + 1) * 512;
  }

  // compute index of the first free slot
  uint64_t _first_free() { return (_first + _used) % _capacity; }

  bool _save_state(uint64_t first, uint64_t used);
  bool _load_state();
  bool _initialize_empty();
};

template <class T>
bool Storage<T>::_save_state(uint64_t first, uint64_t used) {
  uint8_t state[sizeof first + sizeof used];
  memcpy(state, &first, sizeof first);
  memcpy(state + sizeof first, &used, sizeof used);
  return _raw.write(_start_block * 512, state, sizeof state);
}

template <class T>
bool Storage<T>::_initialize_empty() {
  // Publish the marker only after the initial metadata has been written.
  return _save_state(0, 0) &&
         _raw.write(_start_block * 512 + 512 - MAGIC_LENGTH,
                    reinterpret_cast<const uint8_t*>(MAGIC_STRING),
                    MAGIC_LENGTH);
}

template <class T>
bool Storage<T>::_load_state() {
  uint8_t magic[MAGIC_LENGTH];
  bool readable = false;
  for (uint8_t attempt = 0; attempt < STORAGE_LOAD_ATTEMPTS; ++attempt) {
    if (_raw.read(_start_block * 512 + 512 - MAGIC_LENGTH, magic,
                  sizeof magic)) {
      readable = true;
      if (memcmp(magic, MAGIC_STRING, sizeof magic) == 0) {
        uint8_t state[sizeof _first + sizeof _used];
        if (!_raw.read(_start_block * 512, state, sizeof state)) return false;
        memcpy(&_first, state, sizeof _first);
        memcpy(&_used, state + sizeof _first, sizeof _used);
        return _first < _capacity && _used <= _capacity;
      }
    }
    delay(500);
  }
  return readable && _initialize_empty();
}

template <class T>
bool Storage<T>::setup(uint64_t start_block, uint64_t capacity,
                       bool overwrite) {
  _first = _used = _capacity = 0;
  _start_block = STORAGE_INVALID_BLOCK;
  if (capacity <= 1 || start_block > UINT32_MAX ||
      capacity - 1 > UINT32_MAX - start_block) {
    return false;
  }
  _start_block = start_block;
  _capacity = capacity - 1;
  if (overwrite ? _initialize_empty() : _load_state()) return true;
  _start_block = STORAGE_INVALID_BLOCK;
  _capacity = _first = _used = 0;
  return false;
}

template <class T>
bool Storage<T>::push(const T& data) {
  if (_start_block == STORAGE_INVALID_BLOCK || full()) return false;
  if (!_raw.write(_position(_first_free()),
                  reinterpret_cast<const uint8_t*>(&data), sizeof(T)) ||
      !_save_state(_first, _used + 1)) {
    return false;
  }
  ++_used;
  return true;
}

template <class T>
bool Storage<T>::pop() {
  if (_start_block == STORAGE_INVALID_BLOCK || empty()) return false;
  const uint64_t next = (_first + 1) % _capacity;
  if (!_save_state(next, _used - 1)) return false;
  _first = next;
  --_used;
  return true;
}

template <class T>
bool Storage<T>::peek(T* data, uint64_t index) {
  if (_start_block == STORAGE_INVALID_BLOCK || index >= _used) return false;
  return _raw.read(_position((_first + index) % _capacity),
                   reinterpret_cast<uint8_t*>(data), sizeof(T));
}

template <class T>
void Storage<T>::clear() {
  if (_start_block != STORAGE_INVALID_BLOCK && _save_state(0, 0))
    _first = _used = 0;
}

#endif  // SENIOR_PROJECT_RCA_STABLE_LIB_SD_STORAGE_SD_STORAGE_H_
