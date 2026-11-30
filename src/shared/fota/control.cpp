#include "shared/fota/control.h"

#include <string.h>

#include "byte_codec.h"
#include "crc16.h"
#include "shared/fota/packet.h"

using core::LoadLittleEndian16;
using core::StoreLittleEndian16;
using core::StoreLittleEndian32;
using crc::Crc16CcittFalse;

namespace fota {
namespace {

using namespace config;

struct Shape {
  uint16_t length;
  uint8_t first;
  PacketKind kind;
};

constexpr Shape kShapes[] = {
    {kHeaderSize, kHeaderPacketType, PacketKind::kHeader},
    {kDataSize, kDataPacketType, PacketKind::kData},
    {kFeedbackSize, kFeedbackPacketType, PacketKind::kFeedback},
    {kStartReplySize, kStartReplyType, PacketKind::kStartReply},
    {kInstallSize, kInstallKind, PacketKind::kInstall},
    {kStatusSize, kStatusKind, PacketKind::kStatus},
};

void BuildIdentity(const ControlContext& context, const HeaderPacket& header,
                   uint8_t kind, uint8_t* identity) {
  identity[0] = kind;
  identity[1] = kind;
  identity[2] = kProtocolVersion;
  StoreLittleEndian32(&identity[3], context.device);
  identity[7] = context.key_version;
  StoreLittleEndian32(&identity[8], header.session_id);
  StoreLittleEndian32(&identity[12], header.firmware_version);
  StoreLittleEndian32(&identity[16], header.image_crc32);
  StoreLittleEndian32(&identity[20], header.firmware_size);
  memcpy(&identity[24], header.image_hmac, kTagBytes);
}

bool ReportValid(const StatusReport& report) {
  const uint8_t phase = static_cast<uint8_t>(report.phase);
  if ((phase < 1U) || (phase > 3U)) {
    return false;
  }
  if ((report.phase == StatusPhase::kPage) != (report.page != kNoPage)) {
    return false;
  }
  if (report.success) {
    return (report.phase == StatusPhase::kInstall) && (report.reason == 0U);
  }
  return (report.reason == 1U) || (report.reason == kStatusError);
}

void SealStartReply(uint8_t* packet) {
  const uint16_t crc =
      Crc16CcittFalse(packet, kStartReplySize - 2U, kCrc16Initial);
  StoreLittleEndian16(&packet[kStartReplySize - 2U], crc);
}

}  // namespace

PacketKind ClassifyPacket(const uint8_t* packet, size_t length) {
  if ((packet == nullptr) || (length == 0U)) {
    return PacketKind::kUnknown;
  }
  for (const Shape& shape : kShapes) {
    if ((shape.first == packet[0]) && (shape.length == length)) {
      return shape.kind;
    }
  }
  return PacketKind::kUnknown;
}

FotaStatus EncodeStartReply(const uint8_t* request, size_t request_length,
                            bool accepted, uint16_t page, uint8_t* output,
                            size_t capacity) {
  HeaderPacket header{};
  if ((output == nullptr) || (capacity < kStartReplySize) ||
      (request_length != kHeaderSize) ||
      (DecodeHeader(request, request_length, header) != FotaStatus::kOk)) {
    return FotaStatus::kInvalidArgument;
  }
  if (accepted && (page >= PageCount(header.firmware_size))) {
    return FotaStatus::kInvalidArgument;
  }
  output[0] = kStartReplyType;
  output[1] = kStartReplyVersion;
  output[2] = accepted ? kStartAck : kStartNack;
  StoreLittleEndian16(&output[3], accepted ? page : kNoPage);
  memcpy(&output[kStartReplyPrefixSize], request, kHeaderSize);
  SealStartReply(output);
  return FotaStatus::kOk;
}

FotaStatus DecodeStartReply(const uint8_t* packet, size_t length,
                            const uint8_t* request, size_t request_length,
                            bool& accepted, uint16_t& page) {
  HeaderPacket header{};
  if ((packet == nullptr) || (request == nullptr) ||
      (DecodeHeader(request, request_length, header) != FotaStatus::kOk)) {
    return FotaStatus::kInvalidArgument;
  }
  if (length != kStartReplySize) {
    return FotaStatus::kInvalidPacket;
  }
  const uint16_t crc =
      Crc16CcittFalse(packet, kStartReplySize - 2U, kCrc16Initial);
  const bool framed =
      (packet[0] == kStartReplyType) && (packet[1] == kStartReplyVersion) &&
      (crc == LoadLittleEndian16(&packet[kStartReplySize - 2U])) &&
      (memcmp(&packet[kStartReplyPrefixSize], request, kHeaderSize) == 0);
  const uint16_t resume = LoadLittleEndian16(&packet[3]);
  if (!framed) {
    return FotaStatus::kInvalidPacket;
  }
  if ((packet[2] == kStartNack) && (resume == kNoPage)) {
    accepted = false;
    page = kNoPage;
    return FotaStatus::kOk;
  }
  if ((packet[2] == kStartAck) && (resume < PageCount(header.firmware_size))) {
    accepted = true;
    page = resume;
    return FotaStatus::kOk;
  }
  return FotaStatus::kInvalidPacket;
}

FotaStatus EncodeInstallRequest(const ControlContext& context,
                                const HeaderPacket& header, uint8_t* output,
                                size_t capacity) {
  if ((output == nullptr) || (capacity < kInstallSize)) {
    return FotaStatus::kInvalidArgument;
  }
  BuildIdentity(context, header, kInstallKind, output);
  return HmacSha256(context.keys.install, kKeyBytes, output, kIdentitySize,
                    &output[kIdentitySize]);
}

FotaStatus VerifyInstallRequest(const ControlContext& context,
                                const HeaderPacket& header,
                                const uint8_t* packet, size_t length) {
  if (packet == nullptr) {
    return FotaStatus::kInvalidArgument;
  }
  if (length != kInstallSize) {
    return FotaStatus::kInvalidPacket;
  }
  uint8_t expected[kInstallSize];
  const FotaStatus status =
      EncodeInstallRequest(context, header, expected, sizeof expected);
  if (status != FotaStatus::kOk) {
    return status;
  }
  return TagsEqual(expected, packet, kInstallSize)
             ? FotaStatus::kOk
             : FotaStatus::kAuthenticationFailure;
}

FotaStatus EncodeStatus(const ControlContext& context,
                        const HeaderPacket& header, const StatusReport& report,
                        uint8_t* output, size_t capacity) {
  if ((output == nullptr) || (capacity < kStatusSize) || !ReportValid(report)) {
    return FotaStatus::kInvalidArgument;
  }
  BuildIdentity(context, header, kStatusKind, output);
  output[kIdentitySize] = static_cast<uint8_t>(report.phase);
  output[kIdentitySize + 1U] = report.success ? kStatusOk : kStatusError;
  output[kIdentitySize + 2U] = report.reason;
  StoreLittleEndian16(&output[kIdentitySize + 3U], report.page);
  return HmacSha256(context.keys.status, kKeyBytes, output, kStatusBodySize,
                    &output[kStatusBodySize]);
}

FotaStatus VerifyStatus(const ControlContext& context,
                        const HeaderPacket& header, const uint8_t* packet,
                        size_t length, StatusReport& report) {
  if (packet == nullptr) {
    return FotaStatus::kInvalidArgument;
  }
  if ((length != kStatusSize) || (packet[0] != kStatusKind)) {
    return FotaStatus::kInvalidPacket;
  }
  uint8_t tag[kTagBytes];
  uint8_t identity[kIdentitySize];
  BuildIdentity(context, header, kStatusKind, identity);
  const FotaStatus status =
      HmacSha256(context.keys.status, kKeyBytes, packet, kStatusBodySize, tag);
  if (status != FotaStatus::kOk) {
    return status;
  }
  const bool tag_ok = TagsEqual(tag, &packet[kStatusBodySize], kTagBytes);
  const bool identity_ok = TagsEqual(identity, packet, kIdentitySize);
  if (!tag_ok || !identity_ok) {
    return FotaStatus::kAuthenticationFailure;
  }
  const uint8_t code = packet[kIdentitySize + 1U];
  const StatusReport parsed{static_cast<StatusPhase>(packet[kIdentitySize]),
                            code == kStatusOk, packet[kIdentitySize + 2U],
                            LoadLittleEndian16(&packet[kIdentitySize + 3U])};
  if (((code != kStatusOk) && (code != kStatusError)) || !ReportValid(parsed)) {
    return FotaStatus::kInvalidPacket;
  }
  report = parsed;
  return FotaStatus::kOk;
}

}  // namespace fota
