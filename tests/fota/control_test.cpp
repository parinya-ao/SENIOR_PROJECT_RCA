#include "shared/fota/control.h"

#include <assert.h>
#include <string.h>

#include "byte_codec.h"
#include "crc16.h"
#include "reference_vectors.h"

using core::StoreLittleEndian16;
using crc::Crc16CcittFalse;

namespace {
using namespace fota;

ControlContext Context() {
  ControlContext context{};
  context.device = 1U;
  context.key_version = 1U;
  memcpy(context.keys.install, fota_test::kInstallKey, kKeyBytes);
  memcpy(context.keys.status, fota_test::kStatusKey, kKeyBytes);
  return context;
}

HeaderPacket Header() {
  HeaderPacket header{};
  assert(DecodeHeader(fota_test::kHeaderVector, sizeof fota_test::kHeaderVector,
                      header) == FotaStatus::kOk);
  return header;
}

void ClassifiesEveryPacket() {
  assert(ClassifyPacket(fota_test::kHeaderVector, 52U) == PacketKind::kHeader);
  assert(ClassifyPacket(fota_test::kDataVector, 138U) == PacketKind::kData);
  assert(ClassifyPacket(fota_test::kFeedbackAckVector, 10U) ==
         PacketKind::kFeedback);
  assert(ClassifyPacket(fota_test::kStartReplyAck, 59U) ==
         PacketKind::kStartReply);
  assert(ClassifyPacket(fota_test::kInstallVector, 88U) ==
         PacketKind::kInstall);
  assert(ClassifyPacket(fota_test::kStatusInstallOk, 93U) ==
         PacketKind::kStatus);
  assert(ClassifyPacket(fota_test::kInstallVector, 87U) ==
         PacketKind::kUnknown);
  assert(ClassifyPacket(fota_test::kHeaderVector, 0U) == PacketKind::kUnknown);
  assert(ClassifyPacket(nullptr, 52U) == PacketKind::kUnknown);
  uint8_t bad[52];
  memcpy(bad, fota_test::kHeaderVector, 52U);
  bad[0] = 0x7FU;
  assert(ClassifyPacket(bad, 52U) == PacketKind::kUnknown);
}

void InstallMatchesReferenceAndRejectsTamper() {
  const ControlContext context = Context();
  const HeaderPacket header = Header();
  uint8_t packet[kInstallSize] = {0U};
  assert(EncodeInstallRequest(context, header, packet, sizeof packet) ==
         FotaStatus::kOk);
  assert(memcmp(packet, fota_test::kInstallVector, kInstallSize) == 0);
  assert(VerifyInstallRequest(context, header, packet, sizeof packet) ==
         FotaStatus::kOk);
  for (size_t index = 0U; index < kInstallSize; ++index) {
    uint8_t copy[kInstallSize];
    memcpy(copy, packet, sizeof copy);
    copy[index] = static_cast<uint8_t>(copy[index] ^ 0x01U);
    assert(VerifyInstallRequest(context, header, copy, sizeof copy) !=
           FotaStatus::kOk);
  }
  HeaderPacket other = header;
  other.session_id += 1U;
  assert(VerifyInstallRequest(context, other, packet, sizeof packet) ==
         FotaStatus::kAuthenticationFailure);
  assert(VerifyInstallRequest(context, header, packet, kInstallSize - 1U) ==
         FotaStatus::kInvalidPacket);
  ControlContext wrong = context;
  wrong.keys.install[0] = static_cast<uint8_t>(wrong.keys.install[0] ^ 1U);
  assert(VerifyInstallRequest(wrong, header, packet, sizeof packet) ==
         FotaStatus::kAuthenticationFailure);
  wrong = context;
  wrong.device = 2U;
  assert(VerifyInstallRequest(wrong, header, packet, sizeof packet) ==
         FotaStatus::kAuthenticationFailure);
}

void StatusMatchesReference() {
  const ControlContext context = Context();
  const HeaderPacket header = Header();
  const StatusReport install_ok{StatusPhase::kInstall, true, 0U, kNoPage};
  const StatusReport page_error{StatusPhase::kPage, false, 1U, 3U};
  const StatusReport negotiation{StatusPhase::kNegotiation, false, 2U, kNoPage};
  uint8_t packet[kStatusSize];
  StatusReport report{};
  assert(EncodeStatus(context, header, install_ok, packet, sizeof packet) ==
         FotaStatus::kOk);
  assert(memcmp(packet, fota_test::kStatusInstallOk, kStatusSize) == 0);
  assert(VerifyStatus(context, header, packet, sizeof packet, report) ==
         FotaStatus::kOk);
  assert(report.phase == StatusPhase::kInstall && report.success &&
         report.reason == 0U && report.page == kNoPage);
  assert(EncodeStatus(context, header, page_error, packet, sizeof packet) ==
         FotaStatus::kOk);
  assert(memcmp(packet, fota_test::kStatusPageError, kStatusSize) == 0);
  assert(VerifyStatus(context, header, packet, sizeof packet, report) ==
         FotaStatus::kOk);
  assert(report.phase == StatusPhase::kPage && !report.success &&
         report.reason == 1U && report.page == 3U);
  assert(EncodeStatus(context, header, negotiation, packet, sizeof packet) ==
         FotaStatus::kOk);
  assert(memcmp(packet, fota_test::kStatusNegotiationError, kStatusSize) == 0);
}

void StatusRejectsTamperAndWrongBinding() {
  const ControlContext context = Context();
  const HeaderPacket header = Header();
  StatusReport report{};
  for (size_t index = 0U; index < kStatusSize; ++index) {
    uint8_t copy[kStatusSize];
    memcpy(copy, fota_test::kStatusPageError, sizeof copy);
    copy[index] = static_cast<uint8_t>(copy[index] ^ 0x01U);
    assert(VerifyStatus(context, header, copy, sizeof copy, report) !=
           FotaStatus::kOk);
  }
  HeaderPacket other = header;
  other.firmware_version += 1U;
  assert(VerifyStatus(context, other, fota_test::kStatusPageError, kStatusSize,
                      report) == FotaStatus::kAuthenticationFailure);
  assert(VerifyStatus(context, header, fota_test::kStatusPageError,
                      kStatusSize - 1U, report) == FotaStatus::kInvalidPacket);
  assert(VerifyStatus(context, header, fota_test::kInstallVector, kInstallSize,
                      report) == FotaStatus::kInvalidPacket);
}

FotaStatus VerifyForged(const ControlContext& context,
                        const HeaderPacket& header, uint8_t phase, uint8_t code,
                        uint8_t reason, uint16_t page) {
  uint8_t packet[kStatusSize];
  memcpy(packet, fota_test::kStatusInstallOk, kStatusSize);
  packet[kIdentitySize] = phase;
  packet[kIdentitySize + 1U] = code;
  packet[kIdentitySize + 2U] = reason;
  StoreLittleEndian16(&packet[kIdentitySize + 3U], page);
  assert(HmacSha256(context.keys.status, kKeyBytes, packet, kIdentitySize + 5U,
                    &packet[kIdentitySize + 5U]) == FotaStatus::kOk);
  StatusReport report{};
  return VerifyStatus(context, header, packet, sizeof packet, report);
}

void StatusRejectsAuthenticFieldViolations() {
  const ControlContext context = Context();
  const HeaderPacket header = Header();
  assert(VerifyForged(context, header, 3U, 1U, 0U, 0xFFFFU) == FotaStatus::kOk);
  assert(VerifyForged(context, header, 4U, 1U, 0U, 0xFFFFU) ==
         FotaStatus::kInvalidPacket);
  assert(VerifyForged(context, header, 0U, 1U, 0U, 0xFFFFU) ==
         FotaStatus::kInvalidPacket);
  assert(VerifyForged(context, header, 3U, 0U, 1U, 0xFFFFU) ==
         FotaStatus::kInvalidPacket);
  assert(VerifyForged(context, header, 3U, 3U, 1U, 0xFFFFU) ==
         FotaStatus::kInvalidPacket);
  assert(VerifyForged(context, header, 2U, 2U, 1U, 0xFFFFU) ==
         FotaStatus::kInvalidPacket);
  assert(VerifyForged(context, header, 3U, 2U, 1U, 5U) ==
         FotaStatus::kInvalidPacket);
  assert(VerifyForged(context, header, 2U, 1U, 0U, 5U) ==
         FotaStatus::kInvalidPacket);
  assert(VerifyForged(context, header, 1U, 1U, 1U, 0xFFFFU) ==
         FotaStatus::kInvalidPacket);
  assert(VerifyForged(context, header, 3U, 2U, 3U, 0xFFFFU) ==
         FotaStatus::kInvalidPacket);
  assert(VerifyForged(context, header, 3U, 2U, 2U, 0xFFFFU) == FotaStatus::kOk);
}

void StatusEncodeRejectsInvalidReports() {
  const ControlContext context = Context();
  const HeaderPacket header = Header();
  uint8_t packet[kStatusSize];
  const StatusReport bad_success{StatusPhase::kPage, true, 0U, 1U};
  const StatusReport bad_reason{StatusPhase::kInstall, false, 9U, kNoPage};
  assert(EncodeStatus(context, header, bad_success, packet, sizeof packet) ==
         FotaStatus::kInvalidArgument);
  assert(EncodeStatus(context, header, bad_reason, packet, sizeof packet) ==
         FotaStatus::kInvalidArgument);
  const StatusReport ok{StatusPhase::kInstall, true, 0U, kNoPage};
  assert(EncodeStatus(context, header, ok, packet, kStatusSize - 1U) ==
         FotaStatus::kInvalidArgument);
}

void StartReplyMatchesReference() {
  uint8_t packet[kStartReplySize];
  assert(EncodeStartReply(fota_test::kHeaderVector, 52U, true, 0U, packet,
                          sizeof packet) == FotaStatus::kOk);
  assert(memcmp(packet, fota_test::kStartReplyAck, kStartReplySize) == 0);
  bool accepted = false;
  uint16_t page = 7U;
  assert(DecodeStartReply(packet, sizeof packet, fota_test::kHeaderVector, 52U,
                          accepted, page) == FotaStatus::kOk);
  assert(accepted && page == 0U);
  assert(EncodeStartReply(fota_test::kHeaderVector, 52U, false, 0U, packet,
                          sizeof packet) == FotaStatus::kOk);
  assert(memcmp(packet, fota_test::kStartReplyNack, kStartReplySize) == 0);
  assert(DecodeStartReply(packet, sizeof packet, fota_test::kHeaderVector, 52U,
                          accepted, page) == FotaStatus::kOk);
  assert(!accepted && page == kNoPage);
  assert(EncodeStartReply(fota_test::kHeaderVector, 52U, true, 1U, packet,
                          sizeof packet) == FotaStatus::kInvalidArgument);
}

void StartReplyRejectsBadInput() {
  bool accepted = false;
  uint16_t page = 0U;
  for (size_t index = 0U; index < kStartReplySize; ++index) {
    uint8_t copy[kStartReplySize];
    memcpy(copy, fota_test::kStartReplyAck, sizeof copy);
    copy[index] = static_cast<uint8_t>(copy[index] ^ 0x01U);
    assert(DecodeStartReply(copy, sizeof copy, fota_test::kHeaderVector, 52U,
                            accepted, page) != FotaStatus::kOk);
  }
  uint8_t other[52];
  memcpy(other, fota_test::kHeaderVector, 52U);
  other[2] = static_cast<uint8_t>(other[2] ^ 1U);
  assert(DecodeStartReply(fota_test::kStartReplyAck, kStartReplySize, other,
                          52U, accepted, page) != FotaStatus::kOk);
  assert(DecodeStartReply(fota_test::kStartReplyAck, kStartReplySize - 1U,
                          fota_test::kHeaderVector, 52U, accepted,
                          page) == FotaStatus::kInvalidPacket);
  uint8_t forged[kStartReplySize];
  memcpy(forged, fota_test::kStartReplyNack, kStartReplySize);
  StoreLittleEndian16(&forged[3], 0U);
  StoreLittleEndian16(&forged[kStartReplySize - 2U],
                      Crc16CcittFalse(forged, kStartReplySize - 2U, 0xFFFFU));
  assert(DecodeStartReply(forged, kStartReplySize, fota_test::kHeaderVector,
                          52U, accepted, page) == FotaStatus::kInvalidPacket);
  memcpy(forged, fota_test::kStartReplyAck, kStartReplySize);
  StoreLittleEndian16(&forged[3], 1U);
  StoreLittleEndian16(&forged[kStartReplySize - 2U],
                      Crc16CcittFalse(forged, kStartReplySize - 2U, 0xFFFFU));
  assert(DecodeStartReply(forged, kStartReplySize, fota_test::kHeaderVector,
                          52U, accepted, page) == FotaStatus::kInvalidPacket);
}
}  // namespace

int main() {
  ClassifiesEveryPacket();
  InstallMatchesReferenceAndRejectsTamper();
  StatusMatchesReference();
  StatusRejectsTamperAndWrongBinding();
  StatusRejectsAuthenticFieldViolations();
  StatusEncodeRejectsInvalidReports();
  StartReplyMatchesReference();
  StartReplyRejectsBadInput();
  return 0;
}
