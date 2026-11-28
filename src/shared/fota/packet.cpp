#include "shared/fota/packet.h"

#include <string.h>

#include "byte_codec.h"
#include "crc16.h"

namespace fota {
namespace {

using namespace config;

bool CanWrite(const uint8_t* output, size_t capacity, size_t needed) {
  return (output != nullptr) && (capacity >= needed);
}

void Seal(uint8_t* packet, uint16_t size) {
  const uint16_t crc = iw::crc::Crc16CcittFalse(
      packet, static_cast<size_t>(size) - 2U, kCrc16Initial);
  iw::core::StoreLittleEndian16(&packet[size - 2U], crc);
}

bool CrcMatches(const uint8_t* packet, uint16_t size) {
  const uint16_t expected = iw::crc::Crc16CcittFalse(
      packet, static_cast<size_t>(size) - 2U, kCrc16Initial);
  return expected == iw::core::LoadLittleEndian16(&packet[size - 2U]);
}

FotaStatus CheckInput(const uint8_t* input, size_t length, uint16_t size,
                      uint8_t type) {
  if (input == nullptr) {
    return FotaStatus::kInvalidArgument;
  }
  if ((length != size) || (input[0] != type) || !CrcMatches(input, size)) {
    return FotaStatus::kInvalidPacket;
  }
  return FotaStatus::kOk;
}

bool BitmapFits(uint8_t bitmap) {
  return (static_cast<uint16_t>(bitmap) >> kWindowSize) == 0U;
}

}  // namespace

FotaStatus EncodeHeader(const HeaderPacket& header, uint8_t* output,
                        size_t capacity) {
  if (!CanWrite(output, capacity, kHeaderSize) ||
      (header.firmware_size == 0U)) {
    return FotaStatus::kInvalidArgument;
  }
  memset(output, 0, kHeaderSize);
  output[0] = kHeaderPacketType;
  output[1] = kProtocolVersion;
  iw::core::StoreLittleEndian32(&output[kHeaderSessionIdOffset],
                                header.session_id);
  iw::core::StoreLittleEndian32(&output[kHeaderFirmwareSizeOffset],
                                header.firmware_size);
  iw::core::StoreLittleEndian32(&output[kHeaderFirmwareVersionOffset],
                                header.firmware_version);
  iw::core::StoreLittleEndian32(&output[kHeaderImageCrc32Offset],
                                header.image_crc32);
  memcpy(&output[kHeaderImageHmacSha256Offset], header.image_hmac,
         kHmacTagSize);
  Seal(output, kHeaderSize);
  return FotaStatus::kOk;
}

FotaStatus DecodeHeader(const uint8_t* input, size_t length,
                        HeaderPacket& header) {
  const FotaStatus status =
      CheckInput(input, length, kHeaderSize, kHeaderPacketType);
  if (status != FotaStatus::kOk) {
    return status;
  }
  const uint32_t size =
      iw::core::LoadLittleEndian32(&input[kHeaderFirmwareSizeOffset]);
  if ((input[1] != kProtocolVersion) || (size == 0U)) {
    return FotaStatus::kInvalidPacket;
  }
  header.session_id =
      iw::core::LoadLittleEndian32(&input[kHeaderSessionIdOffset]);
  header.firmware_size = size;
  header.firmware_version =
      iw::core::LoadLittleEndian32(&input[kHeaderFirmwareVersionOffset]);
  header.image_crc32 =
      iw::core::LoadLittleEndian32(&input[kHeaderImageCrc32Offset]);
  memcpy(header.image_hmac, &input[kHeaderImageHmacSha256Offset], kHmacTagSize);
  return FotaStatus::kOk;
}

FotaStatus EncodeData(const DataPacket& data, uint8_t* output,
                      size_t capacity) {
  if (!CanWrite(output, capacity, kDataSize) || (data.payload_len == 0U) ||
      (data.payload_len > kChunkSizeBytes)) {
    return FotaStatus::kInvalidArgument;
  }
  memset(output, 0, kDataSize);
  output[0] = kDataPacketType;
  iw::core::StoreLittleEndian32(&output[kDataSessionIdOffset], data.session_id);
  iw::core::StoreLittleEndian16(&output[kDataFragmentIndexOffset],
                                data.fragment_index);
  output[kDataPayloadLenOffset] = data.payload_len;
  memcpy(&output[kDataPayloadOffset], data.payload, data.payload_len);
  Seal(output, kDataSize);
  return FotaStatus::kOk;
}

FotaStatus DecodeData(const uint8_t* input, size_t length, DataPacket& data) {
  const FotaStatus status =
      CheckInput(input, length, kDataSize, kDataPacketType);
  if (status != FotaStatus::kOk) {
    return status;
  }
  const uint8_t payload_len = input[kDataPayloadLenOffset];
  if ((payload_len == 0U) || (payload_len > kChunkSizeBytes)) {
    return FotaStatus::kInvalidPacket;
  }
  data.session_id = iw::core::LoadLittleEndian32(&input[kDataSessionIdOffset]);
  data.fragment_index =
      iw::core::LoadLittleEndian16(&input[kDataFragmentIndexOffset]);
  data.payload_len = payload_len;
  memset(data.payload, 0, kChunkSizeBytes);
  memcpy(data.payload, &input[kDataPayloadOffset], payload_len);
  return FotaStatus::kOk;
}

FotaStatus EncodeFeedback(const FeedbackPacket& feedback, uint8_t* output,
                          size_t capacity) {
  const bool reserved = (kWindowSize == 1U) &&
                        ((feedback.window_index & kFeedbackWindowFlag) != 0U);
  if (!CanWrite(output, capacity, kFeedbackSize) || reserved ||
      !BitmapFits(feedback.missing_bitmap)) {
    return FotaStatus::kInvalidArgument;
  }
  const uint16_t wire_index =
      (kWindowSize == 1U)
          ? static_cast<uint16_t>(feedback.window_index | kFeedbackWindowFlag)
          : feedback.window_index;
  memset(output, 0, kFeedbackSize);
  output[0] = kFeedbackPacketType;
  iw::core::StoreLittleEndian32(&output[kFeedbackSessionIdOffset],
                                feedback.session_id);
  iw::core::StoreLittleEndian16(&output[kFeedbackWindowIndexOffset],
                                wire_index);
  output[kFeedbackMissingBitmapOffset] = feedback.missing_bitmap;
  Seal(output, kFeedbackSize);
  return FotaStatus::kOk;
}

FotaStatus DecodeFeedback(const uint8_t* input, size_t length,
                          FeedbackPacket& feedback) {
  const FotaStatus status =
      CheckInput(input, length, kFeedbackSize, kFeedbackPacketType);
  if (status != FotaStatus::kOk) {
    return status;
  }
  uint16_t index =
      iw::core::LoadLittleEndian16(&input[kFeedbackWindowIndexOffset]);
  if (kWindowSize == 1U) {
    if ((index & kFeedbackWindowFlag) == 0U) {
      return FotaStatus::kInvalidPacket;
    }
    index = static_cast<uint16_t>(index ^ kFeedbackWindowFlag);
  }
  const uint8_t bitmap = input[kFeedbackMissingBitmapOffset];
  if (!BitmapFits(bitmap)) {
    return FotaStatus::kInvalidPacket;
  }
  feedback.session_id =
      iw::core::LoadLittleEndian32(&input[kFeedbackSessionIdOffset]);
  feedback.window_index = index;
  feedback.missing_bitmap = bitmap;
  return FotaStatus::kOk;
}

FotaStatus ValidateFeedbackWindow(const FeedbackPacket& feedback,
                                  uint32_t firmware_size) {
  if (firmware_size == 0U) {
    return FotaStatus::kInvalidArgument;
  }
  const uint32_t fragments =
      (firmware_size / kChunkSizeBytes) +
      (((firmware_size % kChunkSizeBytes) != 0U) ? 1U : 0U);
  const uint32_t first =
      static_cast<uint32_t>(feedback.window_index) * kWindowSize;
  if (first >= fragments) {
    return FotaStatus::kInvalidPacket;
  }
  const uint32_t remaining = fragments - first;
  const uint32_t valid_bits =
      (remaining < kWindowSize) ? remaining : kWindowSize;
  return ((static_cast<uint32_t>(feedback.missing_bitmap) >> valid_bits) == 0U)
             ? FotaStatus::kOk
             : FotaStatus::kInvalidPacket;
}

}  // namespace fota
