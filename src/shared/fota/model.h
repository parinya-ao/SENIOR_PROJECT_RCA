#ifndef FOTA_SHARED_FOTA_MODEL_H_
#define FOTA_SHARED_FOTA_MODEL_H_

#include <stddef.h>
#include <stdint.h>

#include "fota_memory_layout.h"
#include "protocol_constants.h"

namespace fota {

enum class FotaStatus : uint8_t {
  kOk,
  kInvalidArgument,
  kInvalidState,
  kInvalidPacket,
  kTimeout,
  kStorageFailure,
  kAuthenticationFailure,
  kRetryExhausted,
  kUnsafeMemoryRange
};

enum class ActionKind : uint8_t {
  kNone,
  kAllocateSession,
  kSendStart,
  kSendRound,
  kWaitAck,
  kSaveInstall,
  kFirstInstall,
  kSaveResult,
  kRetryExhausted,
  kPollInstall,
  kRecordSuccess,
  kPrecheck,
  kWaitPage,
  kStoreFragment,
  kSdWrite,
  kSdSync,
  kSdReadback,
  kCheckpointWrite,
  kCheckpointReadback,
  kClearPage,
  kStartAck,
  kStartNack,
  kStatusError,
  kPageAck,
  kPageNack,
  kReplyDue,
  kPageTimeout,
  kRestoreRx,
  kVerifyStaged,
  kVerifiedWrite,
  kInstallWrite,
  kInstallReadback,
  kSoftwareReset,
  kWatchdogReset,
  kReplayResult,
  kCloseIntent,
  kClearSession,
  kBoot,
  kInspectMetadata,
  kAuthenticateFlash,
  kAuthenticateStaged,
  kAuthenticateGolden,
  kCheckGoldenFlash,
  kClaimWrite,
  kClaimReadback,
  kFlashErase,
  kFlashWrite,
  kFlashReadback,
  kFinalizeWrite,
  kFinalizeReadback,
  kPrepareHandoff,
  kHoldUpdi,
  kJumpApp,
  kCheckActiveFlash
};

inline constexpr uint8_t kMaxActions = 4U;

struct Action {
  ActionKind kind;
  uint32_t arg0;
  uint32_t arg1;
  uint32_t ticket;
};

struct ActionList {
  Action items[kMaxActions];
  uint8_t count;

  void Clear() { count = 0U; }
  [[nodiscard]] bool Push(ActionKind kind, uint32_t arg0, uint32_t arg1,
                          uint32_t ticket) {
    if (count >= kMaxActions) {
      return false;
    }
    items[count] = Action{kind, arg0, arg1, ticket};
    ++count;
    return true;
  }
};

inline constexpr uint32_t kMaxRetryLimit = 255U;
inline constexpr uint32_t kNoTicket = 0xFFFFFFFFU;
using config::kNoPage;
inline constexpr uint8_t kErasedByte = 0xFFU;
inline constexpr uint8_t kMaxPacketBytes = config::kDataSize;
inline constexpr uint8_t kFullMask =
    static_cast<uint8_t>((1U << config::kFragmentsPerPage) - 1U);
inline constexpr uint8_t kWindowMask =
    static_cast<uint8_t>((1U << config::kWindowSize) - 1U);
inline constexpr uint16_t kWindowsPerPage =
    config::kFragmentsPerPage / config::kWindowSize;
inline constexpr uint32_t kMaxFirmwareBytes =
    config::kAppEnd - config::kAppStart;

static_assert(config::kPageSizeBytes % config::kChunkSizeBytes == 0U);
static_assert(config::kFragmentsPerPage <= 8U);
static_assert(config::kAppStart % config::kPageSizeBytes == 0U);
static_assert(config::kAppEnd % config::kPageSizeBytes == 0U);
static_assert(config::kAppStart < config::kAppEnd);
static_assert(config::kSenderStartRetries <= kMaxRetryLimit);
static_assert(config::kSenderFragmentRetries <= kMaxRetryLimit);
static_assert(config::kSenderPageRetries <= kMaxRetryLimit);
static_assert(config::kReceiverReceiveRetries <= kMaxRetryLimit);
static_assert(config::kReceiverSyncRetries <= kMaxRetryLimit);
static_assert(config::kBootloaderInstallRetries <= kMaxRetryLimit);

[[nodiscard]] bool Transferable(uint32_t size);
[[nodiscard]] uint32_t PageCount(uint32_t size);
[[nodiscard]] FotaStatus PageAddress(uint32_t start, uint32_t pages,
                                     uint32_t page, uint32_t& address);
[[nodiscard]] bool AdvanceTicket(uint32_t& ticket);
[[nodiscard]] bool TimeAtOrAfter(uint32_t now, uint32_t deadline);
[[nodiscard]] bool TimeBefore(uint32_t now, uint32_t deadline);
[[nodiscard]] bool TimeAfter(uint32_t now, uint32_t deadline);

}  // namespace fota

#endif
