#ifndef FOTA_RECEIVER_STAGING_H_
#define FOTA_RECEIVER_STAGING_H_

#include <string.h>

#include "crc32.h"
#include "shared/fota/authentication.h"
#include "shared/fota/packet.h"

namespace fota {
using crc::crc32_finalize;
using crc::crc32_update;

inline constexpr uint32_t kMaxStagedPages =
    kMaxFirmwareBytes / config::kPageSizeBytes;

template <typename Storage>
class Staging {
 public:
  Staging(Storage& storage, uint64_t base_offset)
      : storage_(storage), base_(base_offset) {}

  [[nodiscard]] FotaStatus WritePage(uint32_t page, const uint8_t* data) {
    if ((data == nullptr) || (page >= kMaxStagedPages)) {
      return FotaStatus::kInvalidArgument;
    }
    return storage_.write(PageOffset(page), data, config::kPageSizeBytes)
               ? FotaStatus::kOk
               : FotaStatus::kStorageFailure;
  }

  [[nodiscard]] FotaStatus ReadPage(uint32_t page, uint8_t* out) {
    if ((out == nullptr) || (page >= kMaxStagedPages)) {
      return FotaStatus::kInvalidArgument;
    }
    return storage_.read(PageOffset(page), out, config::kPageSizeBytes)
               ? FotaStatus::kOk
               : FotaStatus::kStorageFailure;
  }

  [[nodiscard]] FotaStatus ReadbackMatches(uint32_t page,
                                           const uint8_t* expected) {
    if ((expected == nullptr) || (page >= kMaxStagedPages)) {
      return FotaStatus::kInvalidArgument;
    }
    uint8_t chunk[config::kChunkSizeBytes];
    for (uint32_t index = 0U; index < config::kFragmentsPerPage; ++index) {
      const uint32_t offset = index * config::kChunkSizeBytes;
      if (!storage_.read(PageOffset(page) + offset, chunk,
                         config::kChunkSizeBytes)) {
        return FotaStatus::kStorageFailure;
      }
      if (memcmp(chunk, &expected[offset], config::kChunkSizeBytes) != 0) {
        return FotaStatus::kStorageFailure;
      }
    }
    return FotaStatus::kOk;
  }

  [[nodiscard]] FotaStatus StagedCrc32(uint32_t pages, uint32_t& crc_out) {
    if ((pages == 0U) || (pages > kMaxStagedPages)) {
      return FotaStatus::kInvalidArgument;
    }
    uint8_t chunk[config::kChunkSizeBytes];
    uint32_t crc = crc::CRC32_INITIAL;
    const uint32_t chunks = pages * config::kFragmentsPerPage;
    for (uint32_t index = 0U; index < chunks; ++index) {
      if (!storage_.read(
              base_ + (static_cast<uint64_t>(index) * config::kChunkSizeBytes),
              chunk, config::kChunkSizeBytes)) {
        return FotaStatus::kStorageFailure;
      }
      crc = crc32_update(chunk, config::kChunkSizeBytes, crc);
    }
    crc_out = crc32_finalize(crc);
    return FotaStatus::kOk;
  }

  // `crc` is the finalized CRC-32 of pages [0, page); returns that of
  // [0, page] after reading only `page`. Finalizing twice undoes the output
  // XOR, so `crc32_finalize(crc)` is the running register again.
  [[nodiscard]] FotaStatus ExtendCrc32(uint32_t crc, uint32_t page,
                                       uint32_t& crc_out) {
    if (page >= kMaxStagedPages) {
      return FotaStatus::kInvalidArgument;
    }
    uint8_t chunk[config::kChunkSizeBytes];
    uint32_t running = crc32_finalize(crc);
    for (uint32_t index = 0U; index < config::kFragmentsPerPage; ++index) {
      if (!storage_.read(PageOffset(page) + (index * config::kChunkSizeBytes),
                         chunk, config::kChunkSizeBytes)) {
        return FotaStatus::kStorageFailure;
      }
      running = crc32_update(chunk, config::kChunkSizeBytes, running);
    }
    crc_out = crc32_finalize(running);
    return FotaStatus::kOk;
  }

  [[nodiscard]] FotaStatus Authenticate(const HeaderPacket& header,
                                        const uint8_t* key,
                                        uint32_t& staged_crc_out) {
    if ((key == nullptr) || !Transferable(header.firmware_size)) {
      return FotaStatus::kInvalidArgument;
    }
    FirmwareHmac hmac;
    if (hmac.Start(key, header.firmware_version, header.firmware_size,
                   header.image_crc32) != FotaStatus::kOk) {
      return FotaStatus::kInvalidArgument;
    }
    uint8_t chunk[config::kChunkSizeBytes];
    uint32_t staged_crc = crc::CRC32_INITIAL;
    uint32_t image_crc = crc::CRC32_INITIAL;
    const uint32_t chunks =
        PageCount(header.firmware_size) * config::kFragmentsPerPage;
    for (uint32_t index = 0U; index < chunks; ++index) {
      const uint32_t offset = index * config::kChunkSizeBytes;
      if (!storage_.read(base_ + offset, chunk, config::kChunkSizeBytes)) {
        return FotaStatus::kStorageFailure;
      }
      staged_crc = crc32_update(chunk, config::kChunkSizeBytes, staged_crc);
      const uint32_t remaining = (offset < header.firmware_size)
                                     ? (header.firmware_size - offset)
                                     : 0U;
      const uint32_t prefix = (remaining < config::kChunkSizeBytes)
                                  ? remaining
                                  : config::kChunkSizeBytes;
      if (prefix != 0U) {
        const auto bytes = static_cast<uint16_t>(prefix);
        image_crc = crc32_update(chunk, bytes, image_crc);
        if (hmac.Append(chunk, bytes) != FotaStatus::kOk) {
          return FotaStatus::kAuthenticationFailure;
        }
      }
      for (uint32_t pad = prefix; pad < config::kChunkSizeBytes; ++pad) {
        if (chunk[pad] != kErasedByte) {
          return FotaStatus::kAuthenticationFailure;
        }
      }
    }
    uint8_t tag[kTagBytes];
    if ((crc32_finalize(image_crc) != header.image_crc32) ||
        (hmac.Finish(key, tag) != FotaStatus::kOk) ||
        !TagsEqual(tag, header.image_hmac, kTagBytes)) {
      return FotaStatus::kAuthenticationFailure;
    }
    staged_crc_out = crc32_finalize(staged_crc);
    return FotaStatus::kOk;
  }

 private:
  uint64_t PageOffset(uint32_t page) const {
    return base_ + (static_cast<uint64_t>(page) * config::kPageSizeBytes);
  }

  Storage& storage_;
  uint64_t base_;
};

}  // namespace fota

#endif
