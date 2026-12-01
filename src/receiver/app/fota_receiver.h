#ifndef FOTA_RECEIVER_FOTA_RECEIVER_H_
#define FOTA_RECEIVER_FOTA_RECEIVER_H_

#include <stddef.h>
#include <stdint.h>

#include "protocol_constants.h"
#include "shared/fota/model.h"

namespace fota {

static_assert(config::kWindowSize == 1U);

inline constexpr size_t kImageIdBytes = config::kHeaderSize;

enum class ReceiverState : uint8_t {
  kIdle,
  kPrecheck,
  kReceiving,
  kStaging,
  kWaitInstall,
  kVerifying,
  kCommitting,
  kRebooting,
  kError,
  kStopped
};

enum class ReceiverPhase : uint8_t {
  kNone,
  kWaitRound,
  kCollectFragments,
  kWaitReplyWindow,
  kSendingReply,
  kWaitCommand,
  kWriting,
  kSyncing,
  kCheckpoint,
  kReady,
  kCommitPending
};

enum class ReceiverEventKind : uint8_t {
  kInit,
  kStart,
  kFragment,
  kPageTimeout,
  kReplyDue,
  kInstall,
  kTxDone,
  kTxFailed,
  kTxTimeout,
  kRxReady,
  kRxRecoveryFailed,
  kStartAckSent,
  kRetryExhausted,
  kOpDone,
  kResetFailed,
  kReset,
  kRetry,
  kResume,
  kAbort
};

enum class ReplyKind : uint8_t { kNone, kReplyDue, kPageTimeout };

struct ImageId {
  uint8_t bytes[kImageIdBytes];
};

struct Round {
  uint32_t page;
  uint32_t start;
  uint32_t opens;
  uint32_t latest;
  bool has_closes;
  uint32_t closes;
  uint32_t window;
};

struct ReceiverLimits {
  uint8_t receive;
  uint8_t sync;
  uint32_t write_time;
  uint32_t sync_time;
  uint32_t checkpoint_time;
  uint32_t negotiation_time;
  uint32_t launch_tolerance;
};

struct ReceiverEvent {
  ReceiverEventKind kind = ReceiverEventKind::kInit;
  bool has_session = false;
  uint32_t session = 0U;
  uint32_t size = 0U;
  int32_t page = -1;
  int32_t fragment = -1;
  uint32_t length = 0U;
  uint32_t ticket = kNoTicket;
  bool ok = false;
  bool fresh = false;
  uint32_t now = 0U;
  bool has_round = false;
  Round round{};
  bool saved_result = false;
  ImageId image{};
  bool radio_ready = true;
  bool retryable = true;
  bool checkpoint_valid = false;
  bool has_result_reason = false;
  uint32_t result_reason = 0U;
};

struct ReceiverContext {
  ReceiverLimits limits;
  ReceiverState state;
  ReceiverPhase phase;
  bool has_session;
  uint32_t session;
  uint32_t size;
  uint32_t page;
  uint32_t resume_page;
  uint32_t pages_done;
  uint32_t mask;
  uint32_t receive_left;
  uint32_t write_left;
  uint32_t sync_left;
  uint32_t ticket;
  ActionKind operation;
  bool has_failed_state;
  ReceiverState failed_state;
  bool has_round;
  Round round;
  uint32_t round_id;
  bool has_round_floor;
  uint32_t round_floor;
  ReplyKind reply;
  uint32_t reply_mask;
  uint32_t radio_ticket;
  bool restoring;
  bool has_tx_end;
  uint32_t tx_end;
  bool has_radio_return;
  ReceiverState radio_return;
  ImageId image;
  bool has_operation_deadline;
  uint32_t operation_deadline;
  bool has_staging_deadline;
  uint32_t staging_deadline;
  bool install_accepted;
};

[[nodiscard]] ReceiverLimits DefaultReceiverLimits();
[[nodiscard]] ReceiverContext MakeReceiverContext(const ReceiverLimits& limits);
// Reference R61: whether a START abandons the idle RECEIVING session instead of
// being treated as a repeat of it.
[[nodiscard]] bool StartSupersedes(const ReceiverContext& context,
                                   const ReceiverEvent& event);
[[nodiscard]] FotaStatus StepReceiver(ReceiverContext& context,
                                      const ReceiverEvent& event,
                                      ActionList& actions);

}  // namespace fota

#endif
