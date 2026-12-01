#ifndef FOTA_RECEIVER_FOTA_STORAGE_H_
#define FOTA_RECEIVER_FOTA_STORAGE_H_

#include <string.h>

#include "byte_codec.h"
#include "shared/fota/slot_record.h"

namespace fota {
using core::LoadLittleEndian16;
using core::LoadLittleEndian32;

// Offsets below are partition-relative bytes. Staging is the first half of the
// raw partition and Golden the second; both are whole sectors, so a staging
// write can never reach the MBR, the FAT32 volume or the Golden image.
static_assert(config::kStorageStageBaseOffset == 0U);
static_assert(config::kStorageGoldenBaseOffset == config::kStorageSlotBytes);
static_assert(config::kStorageExtent == 2U * config::kStorageSlotBytes);
static_assert(config::kStorageSlotBytes % config::kStorageSectorBytes == 0U);
static_assert(config::kPageSizeBytes % config::kStorageSectorBytes == 0U);
static_assert(config::kStorageMaxFirmwareBytes <= config::kStorageSlotBytes);

/// Bounded byte access to a validated FOTA partition on a shared SD card.
template <typename Raw>
class FotaStorage {
 public:
  /// Borrow the raw card adapter for the lifetime of the view.
  explicit FotaStorage(Raw& raw) : raw_(raw) {}

  bool OpenRaw(const RawLayout& layout, uint32_t capacity_sectors) {
    base_ = 0U;
    if (layout.data_start != config::kStorageRawLba ||
        layout.golden != config::kStorageGoldenLba ||
        (layout.staged != 0U && layout.staged != layout.data_start) ||
        capacity_sectors < config::kStorageRawLba ||
        capacity_sectors - config::kStorageRawLba <
            config::kStorageExtent / config::kStorageSectorBytes)
      return false;
    base_ = ByteOffset(layout.data_start);
    return true;
  }

  /// Keep both slots inaccessible until MBR and FAT32 geometry agree.
  bool Open(uint32_t capacity_sectors) {
    base_ = 0U;
    uint8_t sector[config::kStorageSectorBytes];
    Partition entries[4]{};
    if (capacity_sectors == 0U || !raw_.read(0U, sector, sizeof sector) ||
        !Signature(sector) || !ReadTable(sector, capacity_sectors, entries)) {
      return false;
    }
    const Partition& fat = entries[0];
    const Partition& fota = entries[1];
    if ((fat.type != 0x0BU && fat.type != 0x0CU) ||
        fota.type != config::kStorageRawPartitionType ||
        fota.start != config::kStorageRawLba ||
        fota.count != config::kStorageExtent / config::kStorageSectorBytes ||
        !raw_.read(ByteOffset(fat.start), sector, sizeof sector) ||
        !Fat32Fits(sector, fat.count)) {
      return false;
    }
    base_ = ByteOffset(fota.start);
    return true;
  }

  /// Offset zero is the validated raw partition base.
  bool read(uint64_t offset, uint8_t* data, uint16_t length) {
    return base_ != 0U && Fits(offset, length, config::kStorageExtent) &&
           raw_.read(base_ + offset, data, length);
  }

  /// Only staging accepts firmware writes, including across sector boundaries.
  bool write(uint64_t offset, const uint8_t* data, uint16_t length) {
    return base_ != 0U && Fits(offset, length, config::kStorageSlotBytes) &&
           raw_.write(base_ + offset, data, length);
  }

 private:
  struct Partition {
    uint8_t type;
    uint32_t start;
    uint32_t count;
  };

  static bool InCard(const Partition& part, uint8_t flag, uint32_t capacity) {
    if (part.type == 0U)
      return flag == 0U && part.start == 0U && part.count == 0U;
    return (flag == 0U || flag == 0x80U) && part.start != 0U &&
           part.count != 0U && part.start < capacity &&
           part.count <= capacity - part.start;
  }

  static bool Overlaps(const Partition& left, const Partition& right) {
    return left.type != 0U && right.type != 0U &&
           left.start < right.start + right.count &&
           right.start < left.start + left.count;
  }

  static bool ReadTable(const uint8_t* sector, uint32_t capacity,
                        Partition (&entries)[4]) {
    for (uint8_t index = 0U; index < 4U; ++index) {
      const uint8_t* entry = &sector[446U + index * 16U];
      Partition& part = entries[index];
      part = {entry[4], LoadLittleEndian32(entry + 8U),
              LoadLittleEndian32(entry + 12U)};
      if (!InCard(part, entry[0], capacity)) return false;
      for (uint8_t prior = 0U; prior < index; ++prior) {
        if (Overlaps(part, entries[prior])) return false;
      }
    }
    return true;
  }

  static uint64_t ByteOffset(uint32_t sector) {
    return static_cast<uint64_t>(sector) * config::kStorageSectorBytes;
  }

  static bool Fits(uint64_t offset, uint16_t length, uint32_t limit) {
    return offset < limit && length <= limit - offset;
  }

  static bool Signature(const uint8_t* sector) {
    return sector[510] == 0x55U && sector[511] == 0xAAU;
  }

  static bool Fat32Fields(const uint8_t* sector) {
    const uint8_t cluster_sectors = sector[13];
    return Signature(sector) &&
           LoadLittleEndian16(sector + 11U) == config::kStorageSectorBytes &&
           cluster_sectors != 0U && cluster_sectors <= 128U &&
           (cluster_sectors & (cluster_sectors - 1U)) == 0U &&
           LoadLittleEndian16(sector + 17U) == 0U &&
           LoadLittleEndian16(sector + 19U) == 0U &&
           LoadLittleEndian16(sector + 22U) == 0U;
  }

  static bool Fat32Fits(const uint8_t* sector, uint32_t extent) {
    const uint8_t cluster_sectors = sector[13];
    const uint16_t reserved = LoadLittleEndian16(sector + 14U);
    const uint8_t fats = sector[16];
    const uint32_t sectors = LoadLittleEndian32(sector + 32U);
    const uint32_t fat_sectors = LoadLittleEndian32(sector + 36U);
    const uint32_t root = LoadLittleEndian32(sector + 44U);
    if (!Fat32Fields(sector) || reserved == 0U || (fats != 1U && fats != 2U) ||
        sectors <= reserved || sectors > extent || fat_sectors == 0U ||
        fat_sectors > (sectors - reserved) / fats) {
      return false;
    }
    const uint32_t clusters =
        (sectors - reserved - fat_sectors * fats) / cluster_sectors;
    return clusters >= 65525U && clusters < 0x0FFFFFF5U && root >= 2U &&
           root - 2U < clusters && fat_sectors >= (clusters + 129U) / 128U;
  }

  Raw& raw_;
  uint64_t base_ = 0U;
};

}  // namespace fota

#endif
