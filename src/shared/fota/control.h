#ifndef FOTA_SHARED_FOTA_CONTROL_H_
#define FOTA_SHARED_FOTA_CONTROL_H_

#include <stddef.h>
#include <stdint.h>

#include "protocol_constants.h"
#include "shared/fota/authentication.h"
#include "shared/fota/model.h"
#include "shared/fota/packet.h"

namespace fota {

// Generated from the canonical config; these only add the names this module
// uses.
using config::kInstallSize;
using config::kStartAck;
using config::kStartNack;
using config::kStartReplySize;
using config::kStartReplyVersion;
using config::kStatusError;
using config::kStatusOk;
using config::kStatusSize;
inline constexpr uint8_t kStartReplyType = config::kStartReplyPacketType;
inline constexpr uint8_t kInstallKind = config::kInstallPacketType;
inline constexpr uint8_t kStatusKind = config::kStatusPacketType;
inline constexpr size_t kIdentitySize = config::kInstallAuthTagOffset;
inline constexpr size_t kStatusBodySize = config::kStatusAuthTagOffset;
inline constexpr size_t kStartReplyPrefixSize =
    config::kStartReplyRequestOffset;

static_assert(kIdentitySize == config::kStatusPhaseOffset);
static_assert(kInstallSize == kIdentitySize + kTagBytes);
static_assert(kStatusSize == kStatusBodySize + kTagBytes);

enum class PacketKind : uint8_t {
  kUnknown,
  kHeader,
  kData,
  kFeedback,
  kStartReply,
  kInstall,
  kStatus
};
enum class StatusPhase : uint8_t {
  kUnset = 0U,
  kNegotiation = config::kPhaseNegotiation,
  kPage = config::kPhasePage,
  kInstall = config::kPhaseInstall
};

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
[[nodiscard]] FotaStatus EncodeStartReply(const uint8_t* request,
                                          size_t request_length, bool accepted,
                                          uint16_t page, uint8_t* output,
                                          size_t capacity);
[[nodiscard]] FotaStatus DecodeStartReply(const uint8_t* packet, size_t length,
                                          const uint8_t* request,
                                          size_t request_length, bool& accepted,
                                          uint16_t& page);
[[nodiscard]] FotaStatus EncodeInstallRequest(const ControlContext& context,
                                              const HeaderPacket& header,
                                              uint8_t* output, size_t capacity);
[[nodiscard]] FotaStatus VerifyInstallRequest(const ControlContext& context,
                                              const HeaderPacket& header,
                                              const uint8_t* packet,
                                              size_t length);
[[nodiscard]] FotaStatus EncodeStatus(const ControlContext& context,
                                      const HeaderPacket& header,
                                      const StatusReport& report,
                                      uint8_t* output, size_t capacity);
[[nodiscard]] FotaStatus VerifyStatus(const ControlContext& context,
                                      const HeaderPacket& header,
                                      const uint8_t* packet, size_t length,
                                      StatusReport& report);

}  // namespace fota

#endif
