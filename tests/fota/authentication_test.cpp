#include "shared/fota/authentication.h"

#include <assert.h>
#include <string.h>

#include "reference_vectors.h"

namespace {
using fota::ControlKeys;
using fota::FirmwareHmac;
using fota::FotaStatus;

void HmacMatchesRfc4231CaseOne() {
  uint8_t key[20];
  memset(key, 0x0B, sizeof key);
  const uint8_t message[] = {'H', 'i', ' ', 'T', 'h', 'e', 'r', 'e'};
  const uint8_t expected[32] = {0xB0U, 0x34U, 0x4CU, 0x61U, 0xD8U, 0xDBU, 0x38U,
                                0x53U, 0x5CU, 0xA8U, 0xAFU, 0xCEU, 0xAFU, 0x0BU,
                                0xF1U, 0x2BU, 0x88U, 0x1DU, 0xC2U, 0x00U, 0xC9U,
                                0x83U, 0x3DU, 0xA7U, 0x26U, 0xE9U, 0x37U, 0x6CU,
                                0x2EU, 0x32U, 0xCFU, 0xF7U};
  uint8_t tag[32] = {0U};
  assert(fota::HmacSha256(key, sizeof key, message, sizeof message, tag) ==
         FotaStatus::kOk);
  assert(memcmp(tag, expected, 32U) == 0);
  assert(fota::HmacSha256(nullptr, 20U, message, sizeof message, tag) ==
         FotaStatus::kInvalidArgument);
  assert(fota::HmacSha256(key, sizeof key, nullptr, 1U, tag) ==
         FotaStatus::kInvalidArgument);
}

void KdfMatchesDeviceKeyVector() {
  const char label[] = "IWING-FOTA-DEVICE-AUTH-v1";
  uint8_t derived[32] = {0U};
  assert(fota::DeriveKey(
             fota_test::kRootKey, reinterpret_cast<const uint8_t*>(label),
             sizeof label - 1U, fota_test::kDeviceId,
             sizeof fota_test::kDeviceId, derived) == FotaStatus::kOk);
  assert(memcmp(derived, fota_test::kDeviceKey, 32U) == 0);
}

void ControlKeysAreSeparatedAndBound() {
  ControlKeys keys{};
  assert(fota::DeriveControlKeys(fota_test::kDeviceKey, 1U, 1U, keys) ==
         FotaStatus::kOk);
  assert(memcmp(keys.install, fota_test::kInstallKey, 32U) == 0);
  assert(memcmp(keys.status, fota_test::kStatusKey, 32U) == 0);
  assert(memcmp(keys.install, keys.status, 32U) != 0);
  ControlKeys other{};
  assert(fota::DeriveControlKeys(fota_test::kDeviceKey, 2U, 1U, other) ==
         FotaStatus::kOk);
  assert(memcmp(keys.install, other.install, 32U) != 0);
  assert(fota::DeriveControlKeys(fota_test::kDeviceKey, 1U, 2U, other) ==
         FotaStatus::kOk);
  assert(memcmp(keys.status, other.status, 32U) != 0);
  assert(fota::DeriveControlKeys(nullptr, 1U, 1U, other) ==
         FotaStatus::kInvalidArgument);
}

void FirmwareHmacMatchesGoldenAcrossChunks() {
  FirmwareHmac hmac;
  uint8_t tag[32] = {0U};
  assert(hmac.Start(fota_test::kFirmwareHmacKey, fota_test::kFirmwareVersion,
                    71U, fota_test::kImageCrc32) == FotaStatus::kOk);
  assert(hmac.Append(fota_test::kImage, 30U) == FotaStatus::kOk);
  assert(hmac.Append(&fota_test::kImage[30], 41U) == FotaStatus::kOk);
  assert(hmac.Finish(fota_test::kFirmwareHmacKey, tag) == FotaStatus::kOk);
  assert(memcmp(tag, fota_test::kHeaderHmac, 32U) == 0);
}

void FirmwareHmacEnforcesLengthAndOrder() {
  FirmwareHmac hmac;
  uint8_t tag[32];
  assert(hmac.Append(fota_test::kImage, 1U) == FotaStatus::kInvalidState);
  assert(hmac.Finish(fota_test::kFirmwareHmacKey, tag) ==
         FotaStatus::kInvalidState);
  assert(hmac.Start(fota_test::kFirmwareHmacKey, fota_test::kFirmwareVersion,
                    71U, fota_test::kImageCrc32) == FotaStatus::kOk);
  assert(hmac.Append(fota_test::kImage, 70U) == FotaStatus::kOk);
  assert(hmac.Finish(fota_test::kFirmwareHmacKey, tag) ==
         FotaStatus::kInvalidState);
  assert(hmac.Append(&fota_test::kImage[70], 2U) ==
         FotaStatus::kInvalidArgument);
  assert(hmac.Append(nullptr, 1U) == FotaStatus::kInvalidArgument);
  assert(hmac.Start(nullptr, 1U, 71U, 0U) == FotaStatus::kInvalidArgument);
  assert(hmac.Start(fota_test::kFirmwareHmacKey, 1U, 0U, 0U) ==
         FotaStatus::kInvalidArgument);
}

void FirmwareHmacDetectsTampering() {
  uint8_t image[71];
  memcpy(image, fota_test::kImage, sizeof image);
  image[40] = static_cast<uint8_t>(image[40] ^ 0x01U);
  FirmwareHmac hmac;
  uint8_t tag[32];
  assert(hmac.Start(fota_test::kFirmwareHmacKey, fota_test::kFirmwareVersion,
                    71U, fota_test::kImageCrc32) == FotaStatus::kOk);
  assert(hmac.Append(image, sizeof image) == FotaStatus::kOk);
  assert(hmac.Finish(fota_test::kFirmwareHmacKey, tag) == FotaStatus::kOk);
  assert(!fota::TagsEqual(tag, fota_test::kHeaderHmac, 32U));
  assert(fota::TagsEqual(fota_test::kHeaderHmac, fota_test::kHeaderHmac, 32U));
  assert(!fota::TagsEqual(nullptr, fota_test::kHeaderHmac, 32U));
}
}  // namespace

int main() {
  HmacMatchesRfc4231CaseOne();
  KdfMatchesDeviceKeyVector();
  ControlKeysAreSeparatedAndBound();
  FirmwareHmacMatchesGoldenAcrossChunks();
  FirmwareHmacEnforcesLengthAndOrder();
  FirmwareHmacDetectsTampering();
  return 0;
}
