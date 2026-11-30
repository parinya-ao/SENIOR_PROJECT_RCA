#ifndef FOTA_SENDER_FOTA_SENDER_H_
#define FOTA_SENDER_FOTA_SENDER_H_

#include <stdint.h>

#include "shared/fota/model.h"

namespace fota {

enum class SenderState : uint8_t {
  kIdle,
  kStarting,
  kSending,
  kWaitAck,
  kRequestInstall,
  kWaitResult,
  kError
};

enum class SenderEventKind : uint8_t {
  kInit,
  kStartUpdate,
  kSessionSaved,
  kInstallSaved,
  kInstallSaveFailed,
  kInstallTxDone,
  kInstallTxFailed,
  kPollDue,
  kResultSaved,
  kResultSaveFailed,
  kStartAck,
  kStartNack,
  kStartTimeout,
  kFragmentSent,
  kFragmentFailed,
  kPageSent,
  kPageAck,
  kPageNack,
  kAckTimeout,
  kStatusSuccess,
  kStatusError,
  kResultTimeout,
  kRetryExhausted,
  kRetry,
  kAbort
};

enum class TerminalResult : uint8_t { kNone, kSuccess, kError };

enum class SenderReason : uint8_t {
  kNone,
  kInvalidFile,
  kStorage,
  kRemoteError,
  kStartRejected,
  kStartTimeout,
  kPageFailed,
  kOutcomeUnknown,
  kInstallError,
  kCounterExhausted,
  kInvariantViolated
};

struct SenderLimits {
  uint8_t start;
  uint8_t fragment;
  uint8_t page;
};

struct SenderEvent {
  SenderEventKind kind = SenderEventKind::kInit;
  bool has_session = false;
  uint32_t session = 0U;
  uint32_t size = 0U;
  int32_t page = -1;
  uint32_t mask = 0U;
  uint32_t ticket = kNoTicket;
  bool ok = false;
  bool has_packet = false;
  uint32_t now = 0U;
  uint32_t deadline = 0U;
  TerminalResult terminal = TerminalResult::kNone;
};

struct SenderContext {
  SenderLimits limits;
  SenderState state;
  bool has_session;
  uint32_t session;
  uint32_t size;
  uint32_t page;
  uint32_t pages_done;
  uint32_t pending;
  uint32_t start_left;
  uint32_t page_left;
  uint32_t ticket;
  SenderReason exhausted;
  SenderReason reason;
  bool confirmed;
  bool needs_reconciliation;
  ActionKind operation;
  bool request_present;
  bool result_present;
  uint32_t deadline;
  bool final_ack_exhausted;
  uint32_t window;
};

[[nodiscard]] SenderLimits DefaultSenderLimits();
[[nodiscard]] SenderContext MakeSenderContext(const SenderLimits& limits);
[[nodiscard]] FotaStatus StepSender(SenderContext& context,
                                    const SenderEvent& event,
                                    ActionList& actions);

}  // namespace fota

#endif
