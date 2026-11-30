#include "shared/fota/packet.h"

#include <assert.h>
#include <string.h>

#include "byte_codec.h"
#include "crc16.h"
#include "reference_vectors.h"

using core::StoreLittleEndian16;
using core::StoreLittleEndian32;
using crc::Crc16CcittFalse;

namespace {
using fota::DataPacket;
using fota::FeedbackPacket;
using fota::FotaStatus;
using fota::HeaderPacket;
using namespace fota::config;

void Seal(uint8_t* packet, size_t size) {
  const uint16_t crc = Crc16CcittFalse(packet, size - 2U, 0xFFFFU);
  StoreLittleEndian16(&packet[size - 2U], crc);
}

HeaderPacket ReferenceHeader() {
  HeaderPacket header{};
  header.session_id = fota_test::kSessionId;
  header.firmware_size = 71U;
  header.firmware_version = fota_test::kFirmwareVersion;
  header.image_crc32 = fota_test::kImageCrc32;
  memcpy(header.image_hmac, fota_test::kHeaderHmac, kHmacTagSize);
  return header;
}

void HeaderMatchesReference() {
  uint8_t buffer[kHeaderSize] = {0U};
  assert(fota::EncodeHeader(ReferenceHeader(), buffer, sizeof buffer) ==
         FotaStatus::kOk);
  assert(memcmp(buffer, fota_test::kHeaderVector, kHeaderSize) == 0);
  HeaderPacket decoded{};
  assert(fota::DecodeHeader(buffer, sizeof buffer, decoded) == FotaStatus::kOk);
  assert(decoded.session_id == fota_test::kSessionId);
  assert(decoded.firmware_size == 71U);
  assert(decoded.firmware_version == fota_test::kFirmwareVersion);
  assert(decoded.image_crc32 == fota_test::kImageCrc32);
  assert(memcmp(decoded.image_hmac, fota_test::kHeaderHmac, kHmacTagSize) == 0);
}

void HeaderRejectsEveryCorruptByte() {
  HeaderPacket decoded{};
  for (size_t index = 0U; index < kHeaderSize; ++index) {
    uint8_t buffer[kHeaderSize];
    memcpy(buffer, fota_test::kHeaderVector, kHeaderSize);
    buffer[index] = static_cast<uint8_t>(buffer[index] ^ 0x01U);
    assert(fota::DecodeHeader(buffer, sizeof buffer, decoded) !=
           FotaStatus::kOk);
  }
}

void HeaderRejectsBadShapeAndFields() {
  HeaderPacket decoded{};
  uint8_t buffer[kHeaderSize + 1U];
  memcpy(buffer, fota_test::kHeaderVector, kHeaderSize);
  assert(fota::DecodeHeader(buffer, kHeaderSize - 1U, decoded) ==
         FotaStatus::kInvalidPacket);
  assert(fota::DecodeHeader(buffer, kHeaderSize + 1U, decoded) ==
         FotaStatus::kInvalidPacket);
  assert(fota::DecodeHeader(nullptr, kHeaderSize, decoded) ==
         FotaStatus::kInvalidArgument);
  buffer[1] = 2U;
  Seal(buffer, kHeaderSize);
  assert(fota::DecodeHeader(buffer, kHeaderSize, decoded) ==
         FotaStatus::kInvalidPacket);
  memcpy(buffer, fota_test::kHeaderVector, kHeaderSize);
  buffer[0] = kDataPacketType;
  Seal(buffer, kHeaderSize);
  assert(fota::DecodeHeader(buffer, kHeaderSize, decoded) ==
         FotaStatus::kInvalidPacket);
  memcpy(buffer, fota_test::kHeaderVector, kHeaderSize);
  StoreLittleEndian32(&buffer[kHeaderFirmwareSizeOffset], 0U);
  Seal(buffer, kHeaderSize);
  assert(fota::DecodeHeader(buffer, kHeaderSize, decoded) ==
         FotaStatus::kInvalidPacket);
}

void HeaderEncodeValidatesArguments() {
  uint8_t buffer[kHeaderSize];
  HeaderPacket header = ReferenceHeader();
  assert(fota::EncodeHeader(header, buffer, kHeaderSize - 1U) ==
         FotaStatus::kInvalidArgument);
  assert(fota::EncodeHeader(header, nullptr, kHeaderSize) ==
         FotaStatus::kInvalidArgument);
  header.firmware_size = 0U;
  assert(fota::EncodeHeader(header, buffer, sizeof buffer) ==
         FotaStatus::kInvalidArgument);
}

DataPacket ReferenceData() {
  DataPacket data{};
  data.session_id = fota_test::kSessionId;
  data.fragment_index = 0U;
  data.payload_len = 71U;
  memcpy(data.payload, fota_test::kImage, 71U);
  return data;
}

void DataMatchesReference() {
  uint8_t buffer[kDataSize];
  memset(buffer, 0xA5, sizeof buffer);
  assert(fota::EncodeData(ReferenceData(), buffer, sizeof buffer) ==
         FotaStatus::kOk);
  assert(memcmp(buffer, fota_test::kDataVector, kDataSize) == 0);
  DataPacket decoded{};
  assert(fota::DecodeData(buffer, sizeof buffer, decoded) == FotaStatus::kOk);
  assert(decoded.payload_len == 71U);
  assert(decoded.fragment_index == 0U);
  assert(memcmp(decoded.payload, fota_test::kImage, 71U) == 0);
}

void DataRejectsBadInput() {
  DataPacket decoded{};
  uint8_t buffer[kDataSize];
  for (size_t index = 0U; index < kDataSize; ++index) {
    memcpy(buffer, fota_test::kDataVector, kDataSize);
    buffer[index] = static_cast<uint8_t>(buffer[index] ^ 0x80U);
    assert(fota::DecodeData(buffer, sizeof buffer, decoded) != FotaStatus::kOk);
  }
  memcpy(buffer, fota_test::kDataVector, kDataSize);
  assert(fota::DecodeData(buffer, kDataSize - 1U, decoded) ==
         FotaStatus::kInvalidPacket);
  buffer[kDataPayloadLenOffset] = 0U;
  Seal(buffer, kDataSize);
  assert(fota::DecodeData(buffer, kDataSize, decoded) ==
         FotaStatus::kInvalidPacket);
  buffer[kDataPayloadLenOffset] = static_cast<uint8_t>(kChunkSizeBytes + 1U);
  Seal(buffer, kDataSize);
  assert(fota::DecodeData(buffer, kDataSize, decoded) ==
         FotaStatus::kInvalidPacket);
  DataPacket data = ReferenceData();
  data.payload_len = 0U;
  assert(fota::EncodeData(data, buffer, sizeof buffer) ==
         FotaStatus::kInvalidArgument);
  data.payload_len = static_cast<uint8_t>(kChunkSizeBytes + 1U);
  assert(fota::EncodeData(data, buffer, sizeof buffer) ==
         FotaStatus::kInvalidArgument);
}

void FeedbackMatchesReference() {
  FeedbackPacket nack{fota_test::kSessionId, 3U, 0x01U};
  uint8_t buffer[kFeedbackSize];
  assert(fota::EncodeFeedback(nack, buffer, sizeof buffer) == FotaStatus::kOk);
  assert(memcmp(buffer, fota_test::kFeedbackNackVector, kFeedbackSize) == 0);
  FeedbackPacket decoded{};
  assert(fota::DecodeFeedback(buffer, sizeof buffer, decoded) ==
         FotaStatus::kOk);
  assert(decoded.window_index == 3U && decoded.missing_bitmap == 0x01U);
  FeedbackPacket ack{fota_test::kSessionId, 0U, 0x00U};
  assert(fota::EncodeFeedback(ack, buffer, sizeof buffer) == FotaStatus::kOk);
  assert(memcmp(buffer, fota_test::kFeedbackAckVector, kFeedbackSize) == 0);
}

void FeedbackRejectsBadInput() {
  FeedbackPacket decoded{};
  uint8_t buffer[kFeedbackSize];
  for (size_t index = 0U; index < kFeedbackSize; ++index) {
    memcpy(buffer, fota_test::kFeedbackNackVector, kFeedbackSize);
    buffer[index] = static_cast<uint8_t>(buffer[index] ^ 0x01U);
    assert(fota::DecodeFeedback(buffer, sizeof buffer, decoded) !=
           FotaStatus::kOk);
  }
  memcpy(buffer, fota_test::kFeedbackNackVector, kFeedbackSize);
  buffer[kFeedbackWindowIndexOffset + 1U] = 0U;
  Seal(buffer, kFeedbackSize);
  assert(fota::DecodeFeedback(buffer, kFeedbackSize, decoded) ==
         FotaStatus::kInvalidPacket);
  memcpy(buffer, fota_test::kFeedbackNackVector, kFeedbackSize);
  buffer[kFeedbackMissingBitmapOffset] = 0x02U;
  Seal(buffer, kFeedbackSize);
  assert(fota::DecodeFeedback(buffer, kFeedbackSize, decoded) ==
         FotaStatus::kInvalidPacket);
  FeedbackPacket reserved{fota_test::kSessionId, 0x8000U, 0U};
  assert(fota::EncodeFeedback(reserved, buffer, sizeof buffer) ==
         FotaStatus::kInvalidArgument);
}

void FeedbackWindowMustLieInsideFirmware() {
  const FeedbackPacket window{fota_test::kSessionId, 3U, 0x01U};
  assert(fota::ValidateFeedbackWindow(window, 1024U) == FotaStatus::kOk);
  assert(fota::ValidateFeedbackWindow(window, 384U) ==
         FotaStatus::kInvalidPacket);
  assert(fota::ValidateFeedbackWindow(window, 0U) ==
         FotaStatus::kInvalidArgument);
}
}  // namespace

int main() {
  HeaderMatchesReference();
  HeaderRejectsEveryCorruptByte();
  HeaderRejectsBadShapeAndFields();
  HeaderEncodeValidatesArguments();
  DataMatchesReference();
  DataRejectsBadInput();
  FeedbackMatchesReference();
  FeedbackRejectsBadInput();
  FeedbackWindowMustLieInsideFirmware();
  return 0;
}
