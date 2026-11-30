#include "receiver/app/staging.h"

#include <assert.h>
#include <string.h>

#include "reference_vectors.h"

using crc::crc32_finalize;
using crc::crc32_update;

namespace {
using namespace fota;

constexpr uint32_t kStagedCrc = 0x3318C649U;

class FakeStorage {
 public:
  bool read(uint64_t offset, uint8_t* data, uint16_t length) {
    if (fail_reads || (offset + length > sizeof bytes_)) {
      return false;
    }
    memcpy(data, &bytes_[offset], length);
    return true;
  }
  bool write(uint64_t offset, const uint8_t* data, uint16_t length) {
    if (fail_writes || (offset + length > sizeof bytes_)) {
      return false;
    }
    memcpy(&bytes_[offset], data, length);
    if (corrupt_writes) {
      bytes_[offset] = static_cast<uint8_t>(bytes_[offset] ^ 1U);
    }
    return true;
  }
  uint8_t* bytes() { return bytes_; }
  bool fail_reads = false;
  bool fail_writes = false;
  bool corrupt_writes = false;

 private:
  uint8_t bytes_[4096 + 1024] = {};
};

HeaderPacket Header() {
  HeaderPacket header{};
  assert(DecodeHeader(fota_test::kHeaderVector, config::kHeaderSize, header) ==
         FotaStatus::kOk);
  return header;
}

void Stage(FakeStorage& storage, uint64_t base) {
  uint8_t page[config::kPageSizeBytes];
  memset(page, 0xFF, sizeof page);
  memcpy(page, fota_test::kImage, 71U);
  Staging<FakeStorage> staging(storage, base);
  assert(staging.WritePage(0U, page) == FotaStatus::kOk);
}

void PageRoundTripAndFailures() {
  FakeStorage storage;
  Staging<FakeStorage> staging(storage, 1024U);
  uint8_t page[config::kPageSizeBytes];
  uint8_t back[config::kPageSizeBytes];
  for (size_t index = 0U; index < sizeof page; ++index) {
    page[index] = static_cast<uint8_t>(index * 7U);
  }
  assert(staging.WritePage(2U, page) == FotaStatus::kOk);
  assert(memcmp(&storage.bytes()[1024U + 2U * 512U], page, sizeof page) == 0);
  assert(staging.ReadPage(2U, back) == FotaStatus::kOk &&
         memcmp(back, page, sizeof page) == 0);
  assert(staging.ReadbackMatches(2U, page) == FotaStatus::kOk);
  page[300] = static_cast<uint8_t>(page[300] ^ 1U);
  assert(staging.ReadbackMatches(2U, page) == FotaStatus::kStorageFailure);
  storage.fail_writes = true;
  assert(staging.WritePage(0U, page) == FotaStatus::kStorageFailure);
  storage.fail_writes = false;
  storage.corrupt_writes = true;
  assert(staging.WritePage(0U, page) == FotaStatus::kOk);
  assert(staging.ReadbackMatches(0U, page) == FotaStatus::kStorageFailure);
  storage.corrupt_writes = false;
  storage.fail_reads = true;
  assert(staging.ReadPage(0U, back) == FotaStatus::kStorageFailure);
  assert(staging.ReadPage(0U, nullptr) == FotaStatus::kInvalidArgument);
}

void AuthenticatesGoldenImage() {
  FakeStorage storage;
  Stage(storage, 0U);
  Staging<FakeStorage> staging(storage, 0U);
  uint32_t staged_crc = 0U;
  assert(staging.Authenticate(Header(), fota_test::kFirmwareHmacKey,
                              staged_crc) == FotaStatus::kOk);
  assert(staged_crc == kStagedCrc);
  uint32_t crc = 0U;
  assert(staging.StagedCrc32(1U, crc) == FotaStatus::kOk && crc == kStagedCrc);
}

void RejectsTamperedImagePaddingAndKey() {
  FakeStorage storage;
  Stage(storage, 0U);
  Staging<FakeStorage> staging(storage, 0U);
  uint32_t crc = 0U;
  storage.bytes()[40] = static_cast<uint8_t>(storage.bytes()[40] ^ 1U);
  assert(staging.Authenticate(Header(), fota_test::kFirmwareHmacKey, crc) ==
         FotaStatus::kAuthenticationFailure);
  HeaderPacket forged = Header();
  forged.image_crc32 = crc32_finalize(
      crc32_update(storage.bytes(), forged.firmware_size, crc::CRC32_INITIAL));
  assert(staging.Authenticate(forged, fota_test::kFirmwareHmacKey, crc) ==
         FotaStatus::kAuthenticationFailure);
  storage.bytes()[40] = static_cast<uint8_t>(storage.bytes()[40] ^ 1U);
  storage.bytes()[300] = 0x00U;
  assert(staging.Authenticate(Header(), fota_test::kFirmwareHmacKey, crc) ==
         FotaStatus::kAuthenticationFailure);
  storage.bytes()[300] = 0xFFU;
  uint8_t wrong[kKeyBytes];
  memcpy(wrong, fota_test::kFirmwareHmacKey, kKeyBytes);
  wrong[0] = static_cast<uint8_t>(wrong[0] ^ 1U);
  assert(staging.Authenticate(Header(), wrong, crc) ==
         FotaStatus::kAuthenticationFailure);
  assert(staging.Authenticate(Header(), fota_test::kFirmwareHmacKey, crc) ==
         FotaStatus::kOk);
  storage.fail_reads = true;
  assert(staging.Authenticate(Header(), fota_test::kFirmwareHmacKey, crc) ==
         FotaStatus::kStorageFailure);
  storage.fail_reads = false;
  HeaderPacket oversized = Header();
  oversized.firmware_size = kMaxFirmwareBytes + 1U;
  assert(staging.Authenticate(oversized, fota_test::kFirmwareHmacKey, crc) ==
         FotaStatus::kInvalidArgument);
  assert(staging.Authenticate(Header(), nullptr, crc) ==
         FotaStatus::kInvalidArgument);
}
}  // namespace

int main() {
  PageRoundTripAndFailures();
  AuthenticatesGoldenImage();
  RejectsTamperedImagePaddingAndKey();
  return 0;
}
