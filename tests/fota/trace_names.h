#ifndef FOTA_TESTS_TRACE_NAMES_H_
#define FOTA_TESTS_TRACE_NAMES_H_

#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "shared/fota/model.h"

namespace fota_test {

struct ActionName {
  const char* name;
  fota::ActionKind kind;
};

inline constexpr ActionName kActionNames[] = {
    {"allocate_session", fota::ActionKind::kAllocateSession},
    {"send_start", fota::ActionKind::kSendStart},
    {"send_round", fota::ActionKind::kSendRound},
    {"wait_ack", fota::ActionKind::kWaitAck},
    {"save_install", fota::ActionKind::kSaveInstall},
    {"first_install", fota::ActionKind::kFirstInstall},
    {"save_result", fota::ActionKind::kSaveResult},
    {"retry_exhausted", fota::ActionKind::kRetryExhausted},
    {"poll_install", fota::ActionKind::kPollInstall},
    {"record_success", fota::ActionKind::kRecordSuccess},
    {"precheck", fota::ActionKind::kPrecheck},
    {"wait_page", fota::ActionKind::kWaitPage},
    {"store_fragment", fota::ActionKind::kStoreFragment},
    {"sd_write", fota::ActionKind::kSdWrite},
    {"sd_sync", fota::ActionKind::kSdSync},
    {"sd_readback", fota::ActionKind::kSdReadback},
    {"checkpoint_write", fota::ActionKind::kCheckpointWrite},
    {"checkpoint_readback", fota::ActionKind::kCheckpointReadback},
    {"clear_page", fota::ActionKind::kClearPage},
    {"start_ack", fota::ActionKind::kStartAck},
    {"start_nack", fota::ActionKind::kStartNack},
    {"status_error", fota::ActionKind::kStatusError},
    {"page_ack", fota::ActionKind::kPageAck},
    {"page_nack", fota::ActionKind::kPageNack},
    {"reply_due", fota::ActionKind::kReplyDue},
    {"page_timeout", fota::ActionKind::kPageTimeout},
    {"restore_rx", fota::ActionKind::kRestoreRx},
    {"verify_staged", fota::ActionKind::kVerifyStaged},
    {"verified_write", fota::ActionKind::kVerifiedWrite},
    {"install_write", fota::ActionKind::kInstallWrite},
    {"install_readback", fota::ActionKind::kInstallReadback},
    {"software_reset", fota::ActionKind::kSoftwareReset},
    {"watchdog_reset", fota::ActionKind::kWatchdogReset},
    {"replay_result", fota::ActionKind::kReplayResult},
    {"close_intent", fota::ActionKind::kCloseIntent},
    {"clear_session", fota::ActionKind::kClearSession},
    {"boot", fota::ActionKind::kBoot},
    {"inspect_metadata", fota::ActionKind::kInspectMetadata},
    {"authenticate_flash", fota::ActionKind::kAuthenticateFlash},
    {"authenticate_staged", fota::ActionKind::kAuthenticateStaged},
    {"authenticate_golden", fota::ActionKind::kAuthenticateGolden},
    {"check_golden_flash", fota::ActionKind::kCheckGoldenFlash},
    {"claim_write", fota::ActionKind::kClaimWrite},
    {"claim_readback", fota::ActionKind::kClaimReadback},
    {"flash_erase", fota::ActionKind::kFlashErase},
    {"flash_write", fota::ActionKind::kFlashWrite},
    {"flash_readback", fota::ActionKind::kFlashReadback},
    {"finalize_write", fota::ActionKind::kFinalizeWrite},
    {"finalize_readback", fota::ActionKind::kFinalizeReadback},
    {"prepare_handoff", fota::ActionKind::kPrepareHandoff},
    {"hold_updi", fota::ActionKind::kHoldUpdi},
    {"jump_app", fota::ActionKind::kJumpApp},
};

inline fota::ActionKind ParseAction(const char* name) {
  if (strcmp(name, "-") == 0) {
    return fota::ActionKind::kNone;
  }
  for (const ActionName& entry : kActionNames) {
    if (strcmp(entry.name, name) == 0) {
      return entry.kind;
    }
  }
  fprintf(stderr, "unknown action name %s\n", name);
  assert(false);
  return fota::ActionKind::kNone;
}

class Tokens {
 public:
  explicit Tokens(char* text) : cursor_(text) {}
  const char* Word() {
    while (*cursor_ == ' ') {
      ++cursor_;
    }
    char* start = cursor_;
    while ((*cursor_ != ' ') && (*cursor_ != '\0')) {
      ++cursor_;
    }
    if (*cursor_ != '\0') {
      *cursor_ = '\0';
      ++cursor_;
    }
    return start;
  }
  long long Signed() { return atoll(Word()); }
  uint32_t Unsigned() { return static_cast<uint32_t>(Signed()); }
  bool Flag() { return Signed() != 0; }

 private:
  char* cursor_;
};

template <size_t N>
inline uint8_t IndexOf(const char* const (&names)[N], const char* name) {
  for (size_t index = 0U; index < N; ++index) {
    if (strcmp(names[index], name) == 0) {
      return static_cast<uint8_t>(index);
    }
  }
  fprintf(stderr, "unknown name %s\n", name);
  assert(false);
  return 0U;
}

inline uint32_t TicketFromSigned(long long value) {
  return (value < 0) ? fota::kNoTicket : static_cast<uint32_t>(value);
}

inline bool ParseActions(const char* text, fota::ActionList& list) {
  list.Clear();
  if (strcmp(text, "-") == 0) {
    return true;
  }
  char buffer[256];
  strncpy(buffer, text, sizeof buffer - 1U);
  buffer[sizeof buffer - 1U] = '\0';
  char* outer = nullptr;
  for (char* entry = strtok_r(buffer, ";", &outer); entry != nullptr;
       entry = strtok_r(nullptr, ";", &outer)) {
    char* fields[4] = {nullptr, nullptr, nullptr, nullptr};
    size_t count = 0U;
    char* inner = nullptr;
    for (char* field = strtok_r(entry, ",", &inner);
         (field != nullptr) && (count < 4U);
         field = strtok_r(nullptr, ",", &inner)) {
      fields[count] = field;
      ++count;
    }
    if ((count != 4U) ||
        !list.Push(ParseAction(fields[0]),
                   static_cast<uint32_t>(strtoul(fields[1], nullptr, 10)),
                   static_cast<uint32_t>(strtoul(fields[2], nullptr, 10)),
                   static_cast<uint32_t>(strtoul(fields[3], nullptr, 10)))) {
      return false;
    }
  }
  return true;
}

inline bool SameActions(const fota::ActionList& left,
                        const fota::ActionList& right) {
  if (left.count != right.count) {
    return false;
  }
  for (uint8_t index = 0U; index < left.count; ++index) {
    const fota::Action& a = left.items[index];
    const fota::Action& b = right.items[index];
    if ((a.kind != b.kind) || (a.arg0 != b.arg0) || (a.arg1 != b.arg1) ||
        (a.ticket != b.ticket)) {
      return false;
    }
  }
  return true;
}

}  // namespace fota_test

#endif
