#ifndef FOTA_SHARED_FOTA_AUTHENTICATION_H_
#define FOTA_SHARED_FOTA_AUTHENTICATION_H_

#include <stddef.h>
#include <stdint.h>

#include "SHA256.h"
#include "protocol_constants.h"
#include "shared/fota/model.h"

namespace fota {

inline constexpr size_t kKeyBytes = 32U;
inline constexpr size_t kTagBytes = config::kHmacTagSize;
inline constexpr size_t kMaxAppendBytes = config::kPageSizeBytes;

struct ControlKeys {
  uint8_t install[kKeyBytes];
  uint8_t status[kKeyBytes];
};

[[nodiscard]] FotaStatus HmacSha256(const uint8_t* key, size_t key_length,
                                    const uint8_t* message, size_t length,
                                    uint8_t* tag);
[[nodiscard]] FotaStatus DeriveKey(const uint8_t* key, const uint8_t* label,
                                   size_t label_length, const uint8_t* context,
                                   size_t context_length, uint8_t* output);
[[nodiscard]] FotaStatus DeriveControlKeys(const uint8_t* device_key,
                                           uint32_t device, uint8_t key_version,
                                           ControlKeys& keys);
[[nodiscard]] FotaStatus DeriveGoldenKey(const uint8_t* device_key,
                                         uint32_t device, uint8_t key_version,
                                         uint8_t* key);
[[nodiscard]] bool TagsEqual(const uint8_t* left, const uint8_t* right,
                             size_t length);

class FirmwareHmac {
 public:
  [[nodiscard]] FotaStatus Start(const uint8_t* key, uint32_t firmware_version,
                                 uint32_t firmware_size, uint32_t image_crc32);
  [[nodiscard]] FotaStatus Append(const uint8_t* data, size_t length);
  [[nodiscard]] FotaStatus Finish(const uint8_t* key, uint8_t* tag);

 private:
  SHA256 sha_;
  uint32_t remaining_ = 0U;
  bool open_ = false;
};

}  // namespace fota

#endif
