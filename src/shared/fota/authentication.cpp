#include "shared/fota/authentication.h"

#include "byte_codec.h"

namespace fota {
namespace {

using namespace config;

constexpr char kInstallLabel[] = "IWING-FOTA-INSTALL-AUTH-v1";
constexpr char kStatusLabel[] = "IWING-FOTA-STATUS-AUTH-v1";
constexpr char kGoldenLabel[] = "IWING-FOTA-GOLDEN-IMAGE-v1";
constexpr size_t kContextBytes = 5U;
constexpr uint8_t kKdfCounter[4] = {0U, 0U, 0U, 1U};
constexpr uint8_t kKdfLengthBits[4] = {0U, 0U, 1U, 0U};
constexpr uint8_t kKdfSeparator = 0U;

const uint8_t* AsBytes(const char* text) {
  return reinterpret_cast<const uint8_t*>(text);
}

}  // namespace

FotaStatus HmacSha256(const uint8_t* key, size_t key_length,
                      const uint8_t* message, size_t length, uint8_t* tag) {
  if ((key == nullptr) || (key_length == 0U) || (message == nullptr) ||
      (tag == nullptr)) {
    return FotaStatus::kInvalidArgument;
  }
  SHA256 sha;
  sha.resetHMAC(key, key_length);
  sha.update(message, length);
  sha.finalizeHMAC(key, key_length, tag, kTagBytes);
  sha.clear();
  return FotaStatus::kOk;
}

FotaStatus DeriveKey(const uint8_t* key, const uint8_t* label,
                     size_t label_length, const uint8_t* context,
                     size_t context_length, uint8_t* output) {
  if ((key == nullptr) || (label == nullptr) || (label_length == 0U) ||
      (context == nullptr) || (context_length == 0U) || (output == nullptr)) {
    return FotaStatus::kInvalidArgument;
  }
  SHA256 sha;
  sha.resetHMAC(key, kKeyBytes);
  sha.update(kKdfCounter, sizeof kKdfCounter);
  sha.update(label, label_length);
  sha.update(&kKdfSeparator, 1U);
  sha.update(context, context_length);
  sha.update(kKdfLengthBits, sizeof kKdfLengthBits);
  sha.finalizeHMAC(key, kKeyBytes, output, kKeyBytes);
  sha.clear();
  return FotaStatus::kOk;
}

FotaStatus DeriveControlKeys(const uint8_t* device_key, uint32_t device,
                             uint8_t key_version, ControlKeys& keys) {
  if (device_key == nullptr) {
    return FotaStatus::kInvalidArgument;
  }
  uint8_t context[kContextBytes];
  iw::core::StoreLittleEndian32(context, device);
  context[4] = key_version;
  const FotaStatus install =
      DeriveKey(device_key, AsBytes(kInstallLabel), sizeof kInstallLabel - 1U,
                context, kContextBytes, keys.install);
  if (install != FotaStatus::kOk) {
    return install;
  }
  return DeriveKey(device_key, AsBytes(kStatusLabel), sizeof kStatusLabel - 1U,
                   context, kContextBytes, keys.status);
}

FotaStatus DeriveGoldenKey(const uint8_t* device_key, uint32_t device,
                           uint8_t key_version, uint8_t* key) {
  uint8_t context[kContextBytes];
  iw::core::StoreLittleEndian32(context, device);
  context[4] = key_version;
  return DeriveKey(device_key, AsBytes(kGoldenLabel), sizeof kGoldenLabel - 1U,
                   context, sizeof context, key);
}

bool TagsEqual(const uint8_t* left, const uint8_t* right, size_t length) {
  if ((left == nullptr) || (right == nullptr)) {
    return false;
  }
  uint8_t difference = 0U;
  for (size_t index = 0U; index < length; ++index) {
    difference = static_cast<uint8_t>(
        difference | static_cast<uint8_t>(left[index] ^ right[index]));
  }
  return difference == 0U;
}

FotaStatus FirmwareHmac::Start(const uint8_t* key, uint32_t firmware_version,
                               uint32_t firmware_size, uint32_t image_crc32) {
  if ((key == nullptr) || (firmware_size == 0U)) {
    return FotaStatus::kInvalidArgument;
  }
  uint8_t metadata[kAuthMetadataSize] = {0U};
  metadata[0] = kProtocolVersion;
  iw::core::StoreLittleEndian32(&metadata[kAuthMetadataFirmwareVersionOffset],
                                firmware_version);
  iw::core::StoreLittleEndian32(&metadata[kAuthMetadataFirmwareSizeOffset],
                                firmware_size);
  iw::core::StoreLittleEndian32(&metadata[kAuthMetadataImageCrc32Offset],
                                image_crc32);
  sha_.reset();
  sha_.resetHMAC(key, kKeyBytes);
  sha_.update(metadata, kAuthMetadataSize);
  remaining_ = firmware_size;
  open_ = true;
  return FotaStatus::kOk;
}

FotaStatus FirmwareHmac::Append(const uint8_t* data, size_t length) {
  if (!open_) {
    return FotaStatus::kInvalidState;
  }
  if ((data == nullptr) || (length == 0U) || (length > kMaxAppendBytes) ||
      (length > remaining_)) {
    return FotaStatus::kInvalidArgument;
  }
  sha_.update(data, length);
  remaining_ -= static_cast<uint32_t>(length);
  return FotaStatus::kOk;
}

FotaStatus FirmwareHmac::Finish(const uint8_t* key, uint8_t* tag) {
  if (!open_ || (remaining_ != 0U)) {
    return FotaStatus::kInvalidState;
  }
  if ((key == nullptr) || (tag == nullptr)) {
    return FotaStatus::kInvalidArgument;
  }
  sha_.finalizeHMAC(key, kKeyBytes, tag, kTagBytes);
  sha_.clear();
  open_ = false;
  return FotaStatus::kOk;
}

}  // namespace fota
