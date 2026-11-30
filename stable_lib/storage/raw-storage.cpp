/**
 * @file
 * Utility class definition for raw access to SD card
 *
 * @author Chaiporn Jaikaeo <chaiporn.j@ku.ac.th>
 *
 */

#include "raw-storage.h"

#include <string.h>

namespace {
constexpr uint16_t kBlockBytes = 512;
constexpr uint64_t kCardAddressLimit =
    (static_cast<uint64_t>(UINT32_MAX) + 1U) * kBlockBytes;

bool RangeFits(uint64_t offset, uint16_t length) {
  return offset < kCardAddressLimit && length <= kCardAddressLimit - offset;
}
}  // namespace

uint32_t RawStorage::open() {
  LBA_t sectors = 0;
  if ((disk_initialize(0) & STA_NOINIT) != 0 ||
      disk_ioctl(0, GET_SECTOR_COUNT, &sectors) != RES_OK)
    return 0U;
  return static_cast<uint32_t>(sectors);
}

bool RawStorage::_cache_read(uint32_t sector) {
  if (sector == _cached_pos) return true;
  _cached_pos = RAW_INVALID_VALUE;
  if (disk_read(0, _cached_block, sector, 1) != RES_OK) return false;
  _cached_pos = sector;
  return true;
}

bool RawStorage::_cache_write(uint32_t sector) {
  _cached_pos = RAW_INVALID_VALUE;
  _write_ok = disk_write(0, _cached_block, sector, 1) == RES_OK;
  if (!_write_ok) return false;
  _cached_pos = sector;
  return true;
}

bool RawStorage::read(uint64_t offset, uint8_t* data, uint16_t len) {
  if (len == 0U) return true;
  if (!data || !RangeFits(offset, len)) return false;

  while (len != 0U) {
    const auto sector = static_cast<uint32_t>(BLOCK_POSITION(offset));
    const auto start = static_cast<uint16_t>(BLOCK_OFFSET(offset));
    const uint16_t available = kBlockBytes - start;
    const uint16_t chunk = len < available ? len : available;
    if (!_cache_read(sector)) return false;
    memcpy(data, _cached_block + start, chunk);
    offset += chunk;
    data += chunk;
    len -= chunk;
  }
  return true;
}

bool RawStorage::write(uint64_t offset, const uint8_t* data, uint16_t len) {
  if (len == 0U) return true;
  if (!data || !RangeFits(offset, len)) return false;

  while (len != 0U) {
    const auto sector = static_cast<uint32_t>(BLOCK_POSITION(offset));
    const auto start = static_cast<uint16_t>(BLOCK_OFFSET(offset));
    const uint16_t available = kBlockBytes - start;
    const uint16_t chunk = len < available ? len : available;
    if (chunk != kBlockBytes && !_cache_read(sector)) return false;
    memcpy(_cached_block + start, data, chunk);
    if (!_cache_write(sector)) return false;
    offset += chunk;
    data += chunk;
    len -= chunk;
  }
  return true;
}
