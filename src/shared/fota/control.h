#ifndef FOTA_SHARED_FOTA_CONTROL_H_
#define FOTA_SHARED_FOTA_CONTROL_H_

#include "shared/fota/authentication.h"
#include "shared/fota/packet.h"

namespace fota {

inline constexpr uint8_t kStartReplyType = 0xF0U;
inline constexpr uint8_t kStartReplyVersion = 1U;
inline constexpr uint8_t kStartAck = 1U;
inline constexpr uint8_t kStartNack = 2U;
inline constexpr uint8_t kInstallKind = 1U;
inline constexpr uint8_t kStatusKind = 2U;
inline constexpr uint8_t kStatusOk = 1U;
inline constexpr uint8_t kStatusError = 2U;
inline constexpr size_t kIdentitySize = 56U;
inline constexpr size_t kInstallSize = kIdentitySize + kTagBytes;
inline constexpr size_t kStatusBodySize = kIdentitySize + 5U;
inline constexpr size_t kStatusSize = kStatusBodySize + kTagBytes;
inline constexpr size_t kStartReplyPrefixSize = 5U;
inline constexpr size_t kStartReplySize = kStartReplyPrefixSize + config::kHeaderSize + 2U;

static_assert(kInstallSize == 88U);
static_assert(kStatusSize == 93U);
static_assert(kStartReplySize == 59U);

enum class PacketKind : uint8_t { kUnknown, kHeader, kData, kFeedback, kStartReply, kInstall, kStatus };
enum class StatusPhase : uint8_t { kUnset = 0U, kNegotiation = 1U, kPage = 2U, kInstall = 3U };

struct StatusReport {
  StatusPhase phase;
  bool success;
  uint8_t reason;
  uint16_t page;
};

struct ControlContext {
  uint32_t device;
  uint8_t key_version;
  ControlKeys keys;
};

[[nodiscard]] PacketKind ClassifyPacket(const uint8_t* packet, size_t length);
[[nodiscard]] FotaStatus EncodeStartReply(const uint8_t* request, size_t request_length, bool accepted,
                                          uint16_t page, uint8_t* output, size_t capacity);
[[nodiscard]] FotaStatus DecodeStartReply(const uint8_t* packet, size_t length, const uint8_t* request,
                                          size_t request_length, bool& accepted, uint16_t& page);
[[nodiscard]] FotaStatus EncodeInstallRequest(const ControlContext& context, const HeaderPacket& header,
                                              uint8_t* output, size_t capacity);
[[nodiscard]] FotaStatus VerifyInstallRequest(const ControlContext& context, const HeaderPacket& header,
                                              const uint8_t* packet, size_t length);
[[nodiscard]] FotaStatus EncodeStatus(const ControlContext& context, const HeaderPacket& header,
                                      const StatusReport& report, uint8_t* output, size_t capacity);
[[nodiscard]] FotaStatus VerifyStatus(const ControlContext& context, const HeaderPacket& header,
                                      const uint8_t* packet, size_t length, StatusReport& report);

}  // namespace fota

#endif
