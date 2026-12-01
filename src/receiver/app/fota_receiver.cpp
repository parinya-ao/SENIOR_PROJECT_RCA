#include "receiver/app/fota_receiver.h"

#include <string.h>

namespace fota {
namespace {

using namespace config;

constexpr uint32_t kVerifyBoundMs = kReceiverVerifyTimeMs;
constexpr uint32_t kCommitBoundMs = kReceiverCommitTimeMs;
constexpr uint32_t kResetBoundMs = kReceiverResetTimeMs;

bool SameImage(const ImageId& a, const ImageId& b) {
  return memcmp(a.bytes, b.bytes, kImageIdBytes) == 0;
}

bool SameSession(const ReceiverContext& c, const ReceiverEvent& e) {
  return (e.has_session == c.has_session) &&
         (!e.has_session || (e.session == c.session));
}

bool SameRound(const Round& a, const Round& b) {
  return (a.page == b.page) && (a.start == b.start) && (a.opens == b.opens) &&
         (a.latest == b.latest) && (a.has_closes == b.has_closes) &&
         (!a.has_closes || (a.closes == b.closes)) && (a.window == b.window);
}

bool PageIs(int32_t page, uint32_t value) {
  return (page >= 0) && (static_cast<uint32_t>(page) == value);
}

uint32_t PopCount(uint32_t mask) {
  uint32_t count = 0U;
  for (uint32_t bit = 0U; bit < kFragmentsPerPage; ++bit) {
    count += (mask >> bit) & 1U;
  }
  return count;
}

uint32_t WindowIndex(const Round& w) {
  return (w.page * kWindowsPerPage) + w.window;
}

uint32_t StagingBudget(const ReceiverLimits& l) {
  const uint64_t write = (1ULL + kReceiverWriteRetries + l.sync) * l.write_time;
  const uint64_t sync = (1ULL + l.sync) * l.sync_time;
  const uint64_t total = write + sync + l.checkpoint_time;
  return (total > 0x7FFFFFFFULL) ? 0x7FFFFFFFU : static_cast<uint32_t>(total);
}

void Stop(ReceiverContext& c, ActionList& actions) {
  c.state = ReceiverState::kStopped;
  actions.Clear();
}

void Issue(ReceiverContext& c, ActionList& actions, ActionKind kind,
           uint32_t arg0) {
  if (!AdvanceTicket(c.ticket)) {
    Stop(c, actions);
    return;
  }
  c.operation = kind;
  if (!actions.Push(kind, arg0, 0U, c.ticket)) {
    Stop(c, actions);
  }
}

void Emit(ReceiverContext& c, ActionList& actions, ActionKind kind,
          uint32_t arg0, uint32_t arg1, uint32_t ticket) {
  if (!actions.Push(kind, arg0, arg1, ticket)) {
    Stop(c, actions);
  }
}

bool Schedule(ReceiverContext& c, ActionList& actions, ReplyKind kind) {
  if (!c.has_round) {
    return false;
  }
  if ((kind != ReplyKind::kPageTimeout) && (c.state != ReceiverState::kError)) {
    c.phase = ReceiverPhase::kWaitReplyWindow;
  }
  c.reply = kind;
  Emit(c, actions,
       (kind == ReplyKind::kReplyDue) ? ActionKind::kReplyDue
                                      : ActionKind::kPageTimeout,
       0U, 0U, c.round_id);
  return true;
}

void Fail(ReceiverContext& c, ActionList& actions) {
  const ReceiverState from = c.state;
  c.state = ReceiverState::kError;
  c.has_failed_state = true;
  c.failed_state = from;
  if (from == ReceiverState::kPrecheck) {
    Emit(c, actions, ActionKind::kStatusError, 0U, 0U, 0U);
  } else if ((from == ReceiverState::kStaging) && c.has_round) {
    (void)Schedule(c, actions, ReplyKind::kReplyDue);
  }
}

void Receive(ReceiverContext& c, ActionList& actions, uint32_t page) {
  c.state = ReceiverState::kReceiving;
  c.phase = ReceiverPhase::kWaitRound;
  c.page = page;
  c.mask = 0U;
  c.receive_left = c.limits.receive;
  c.write_left = kReceiverWriteRetries;
  c.sync_left = c.limits.sync;
  Issue(c, actions, ActionKind::kWaitPage, 0U);
}

void Retire(ReceiverContext& c, bool has_tx_end, uint32_t tx_end) {
  if (!c.has_round) {
    return;
  }
  uint32_t boundary = c.round.latest;
  if (has_tx_end) {
    boundary = tx_end;
  } else if (c.round.has_closes) {
    boundary = c.round.closes;
  }
  if (c.state == ReceiverState::kReceiving) {
    c.phase = ReceiverPhase::kWaitRound;
  } else if (c.state == ReceiverState::kWaitInstall) {
    c.phase = ReceiverPhase::kWaitCommand;
  }
  c.has_round = false;
  c.round = Round{};
  c.has_round_floor = true;
  c.round_floor = boundary - c.limits.launch_tolerance;
  c.reply = ReplyKind::kNone;
  c.reply_mask = 0U;
  c.restoring = false;
}

bool MatchesRound(const ReceiverContext& c, const ReceiverEvent& e) {
  return c.has_round && e.has_round && SameRound(e.round, c.round) &&
         (e.ticket == c.round_id) && SameSession(c, e) &&
         SameImage(e.image, c.image);
}

bool MatchesAttempt(const ReceiverContext& c) {
  return c.has_round && (c.reply == ReplyKind::kNone) &&
         ((c.phase == ReceiverPhase::kSendingReply) ||
          (c.state == ReceiverState::kError));
}

bool ReplyMatchesKind(ReplyKind reply, ReceiverEventKind kind) {
  return ((reply == ReplyKind::kReplyDue) &&
          (kind == ReceiverEventKind::kReplyDue)) ||
         ((reply == ReplyKind::kPageTimeout) &&
          (kind == ReceiverEventKind::kPageTimeout));
}

void Due(ReceiverContext& c, const ReceiverEvent& e, ActionList& actions) {
  if (!MatchesRound(c, e) || !ReplyMatchesKind(c.reply, e.kind)) {
    return;
  }
  const Round w = c.round;
  if (TimeBefore(e.now, w.opens) || c.restoring ||
      (c.phase == ReceiverPhase::kSendingReply)) {
    return;
  }
  if (e.kind == ReceiverEventKind::kPageTimeout) {
    c.reply_mask = kFullMask ^ c.mask;
    (void)Schedule(c, actions, ReplyKind::kReplyDue);
    return;
  }
  if (TimeAfter(e.now, w.latest) || ((e.now == w.latest) && !e.radio_ready)) {
    Retire(c, false, 0U);
    return;
  }
  if (!e.radio_ready) {
    return;
  }
  ActionKind kind = ActionKind::kPageAck;
  uint32_t arg0 = WindowIndex(w);
  uint32_t arg1 = 0U;
  if (c.state == ReceiverState::kError) {
    kind = ActionKind::kStatusError;
    arg0 = w.page;
  } else if (c.reply_mask != 0U) {
    kind = ActionKind::kPageNack;
    arg1 = c.reply_mask;
  }
  if (!AdvanceTicket(c.radio_ticket)) {
    Stop(c, actions);
    return;
  }
  if (c.state != ReceiverState::kError) {
    c.phase = ReceiverPhase::kSendingReply;
  }
  c.reply = ReplyKind::kNone;
  Emit(c, actions, kind, arg0, arg1, c.radio_ticket);
}

void BeginRx(ReceiverContext& c, ActionList& actions) {
  c.restoring = true;
  Emit(c, actions, ActionKind::kRestoreRx, 0U, 0U, c.radio_ticket);
}

void RadioEvent(ReceiverContext& c, const ReceiverEvent& e,
                ActionList& actions) {
  if ((e.ticket != c.radio_ticket) || !SameSession(c, e) ||
      !SameImage(e.image, c.image)) {
    return;
  }
  if ((e.kind == ReceiverEventKind::kTxDone) ||
      (e.kind == ReceiverEventKind::kTxFailed) ||
      (e.kind == ReceiverEventKind::kTxTimeout)) {
    if (c.restoring || !MatchesAttempt(c)) {
      return;
    }
    c.has_tx_end = e.kind == ReceiverEventKind::kTxDone;
    c.tx_end = c.has_tx_end ? e.now : 0U;
    BeginRx(c, actions);
    return;
  }
  if (!c.restoring) {
    return;
  }
  const ReceiverState target = c.has_radio_return ? c.radio_return : c.state;
  Retire(c, c.has_tx_end, c.tx_end);
  c.restoring = false;
  c.has_tx_end = false;
  c.tx_end = 0U;
  if (e.kind == ReceiverEventKind::kRxRecoveryFailed) {
    c.state = ReceiverState::kError;
    c.has_radio_return = true;
    c.radio_return = target;
  } else {
    c.state = target;
    c.has_radio_return = false;
  }
}

bool ValidFragment(const ReceiverContext& c, const ReceiverEvent& e) {
  return e.ok && e.has_session && SameSession(c, e) &&
         SameImage(e.image, c.image) && (e.length == kChunkSizeBytes) &&
         (e.page >= 0) && (static_cast<uint32_t>(e.page) < PageCount(c.size)) &&
         (e.fragment >= 0) &&
         (static_cast<uint32_t>(e.fragment) < kFragmentsPerPage);
}

void StoreFragment(ReceiverContext& c, const ReceiverEvent& e,
                   ActionList& actions) {
  const uint32_t fragment = static_cast<uint32_t>(e.fragment);
  const uint32_t bit = 1U << fragment;
  if ((c.mask & bit) == 0U) {
    c.mask |= bit;
    Emit(c, actions, ActionKind::kStoreFragment, fragment, 0U, 0U);
  }
  if (c.mask == kFullMask) {
    c.state = ReceiverState::kStaging;
    c.phase = ReceiverPhase::kWriting;
    c.reply = ReplyKind::kNone;
    Issue(c, actions, ActionKind::kSdWrite, c.page);
    return;
  }
  (void)Schedule(c, actions, ReplyKind::kReplyDue);
}

bool OpenWindow(ReceiverContext& c, const Round& window, ActionList& actions) {
  if (!AdvanceTicket(c.round_id)) {
    Stop(c, actions);
    return false;
  }
  c.has_round = true;
  c.round = window;
  return true;
}

void OpenRound(ReceiverContext& c, const ReceiverEvent& e,
               ActionList& actions) {
  if ((c.state == ReceiverState::kReceiving) && PageIs(e.page, c.page)) {
    if (static_cast<uint32_t>(e.fragment) > PopCount(c.mask)) {
      return;
    }
    if (OpenWindow(c, e.round, actions)) {
      StoreFragment(c, e, actions);
    }
    return;
  }
  const bool replay = ((c.state == ReceiverState::kReceiving) ||
                       (c.state == ReceiverState::kWaitInstall)) &&
                      (c.pages_done != 0U) &&
                      PageIs(e.page, c.pages_done - 1U) && e.checkpoint_valid;
  const bool staged =
      (c.state == ReceiverState::kError) && c.has_failed_state &&
      (c.failed_state == ReceiverState::kStaging) && PageIs(e.page, c.page);
  if ((replay || staged) && OpenWindow(c, e.round, actions)) {
    (void)Schedule(c, actions, ReplyKind::kReplyDue);
  }
}

void Fragment(ReceiverContext& c, const ReceiverEvent& e, ActionList& actions) {
  if (!e.has_round || !ValidFragment(c, e) ||
      (e.round.page != static_cast<uint32_t>(e.page)) ||
      (e.round.window != (static_cast<uint32_t>(e.fragment) / kWindowSize))) {
    return;
  }
  const bool stale =
      c.has_round || c.has_radio_return ||
      (c.has_round_floor && TimeBefore(e.round.start, c.round_floor)) ||
      TimeAfter(e.now, e.round.opens);
  if (!stale) {
    OpenRound(c, e, actions);
  }
}

void CheckpointDone(ReceiverContext& c, ActionList& actions) {
  const uint32_t done = c.page + 1U;
  c.pages_done = done;
  const bool replied = Schedule(c, actions, ReplyKind::kReplyDue);
  Emit(c, actions, ActionKind::kClearPage, 0U, 0U, 0U);
  if (done == PageCount(c.size)) {
    c.phase =
        replied ? ReceiverPhase::kWaitReplyWindow : ReceiverPhase::kWaitCommand;
    c.state = ReceiverState::kWaitInstall;
    c.mask = 0U;
    c.operation = ActionKind::kNone;
    return;
  }
  Receive(c, actions, done);
  if (replied) {
    c.phase = ReceiverPhase::kWaitReplyWindow;
  }
}

void OperationFailed(ReceiverContext& c, const ReceiverEvent& e,
                     ActionList& actions) {
  const bool expired = c.has_staging_deadline &&
                       (c.state == ReceiverState::kStaging) &&
                       TimeAtOrAfter(e.now, c.staging_deadline);
  if (!e.retryable || expired) {
    Fail(c, actions);
  } else if ((c.operation == ActionKind::kSdWrite) && (c.write_left != 0U)) {
    --c.write_left;
    Issue(c, actions, ActionKind::kSdWrite, c.page);
  } else if (((c.operation == ActionKind::kSdSync) ||
              (c.operation == ActionKind::kSdReadback)) &&
             (c.sync_left != 0U)) {
    c.phase = ReceiverPhase::kWriting;
    --c.sync_left;
    Issue(c, actions, ActionKind::kSdWrite, c.page);
  } else {
    Fail(c, actions);
  }
}

void PrecheckCompleted(ReceiverContext& c, const ReceiverEvent& e,
                       ActionList& actions) {
  const uint32_t pages = PageCount(c.size);
  if ((e.page < 0) || (static_cast<uint32_t>(e.page) > pages)) {
    Fail(c, actions);
    return;
  }
  const uint32_t page = static_cast<uint32_t>(e.page);
  if (page == pages) {
    c.state = ReceiverState::kWaitInstall;
    c.phase = ReceiverPhase::kWaitCommand;
    c.pages_done = page;
    c.page = page - 1U;
    c.operation = ActionKind::kNone;
    Emit(c, actions, ActionKind::kStartAck, page - 1U, 0U, 0U);
    return;
  }
  c.pages_done = page;
  c.resume_page = page;
  Emit(c, actions, ActionKind::kStartAck, page, 0U, 0U);
  Receive(c, actions, page);
}

void WriteCompleted(ReceiverContext& c, ActionList& actions) {
  if (c.operation == ActionKind::kSdWrite) {
    c.phase = ReceiverPhase::kSyncing;
    Issue(c, actions, ActionKind::kSdSync, c.page);
  } else if (c.operation == ActionKind::kSdSync) {
    Issue(c, actions, ActionKind::kSdReadback, c.page);
  } else {
    c.phase = ReceiverPhase::kCheckpoint;
    Issue(c, actions, ActionKind::kCheckpointWrite, c.page + 1U);
  }
}

void CommitCompleted(ReceiverContext& c, ActionList& actions) {
  if (c.operation == ActionKind::kVerifyStaged) {
    c.state = ReceiverState::kCommitting;
    c.phase = ReceiverPhase::kReady;
    Issue(c, actions, ActionKind::kVerifiedWrite, 0U);
  } else if (c.operation == ActionKind::kVerifiedWrite) {
    c.phase = ReceiverPhase::kCommitPending;
    Issue(c, actions, ActionKind::kInstallWrite, 0U);
  } else if (c.operation == ActionKind::kInstallWrite) {
    Issue(c, actions, ActionKind::kInstallReadback, 0U);
  } else if (c.operation == ActionKind::kInstallReadback) {
    c.state = ReceiverState::kRebooting;
    c.phase = ReceiverPhase::kNone;
    Issue(c, actions, ActionKind::kSoftwareReset, 0U);
  }
}

void Completed(ReceiverContext& c, const ReceiverEvent& e,
               ActionList& actions) {
  const bool late =
      c.has_operation_deadline && TimeAfter(e.now, c.operation_deadline);
  const bool staging_late = (c.state == ReceiverState::kStaging) &&
                            c.has_staging_deadline &&
                            TimeAfter(e.now, c.staging_deadline);
  if (!e.ok || late || staging_late) {
    OperationFailed(c, e, actions);
    return;
  }
  const ActionKind op = c.operation;
  if (op == ActionKind::kPrecheck) {
    PrecheckCompleted(c, e, actions);
  } else if ((op == ActionKind::kSdWrite) || (op == ActionKind::kSdSync) ||
             (op == ActionKind::kSdReadback)) {
    WriteCompleted(c, actions);
  } else if (op == ActionKind::kCheckpointWrite) {
    Issue(c, actions, ActionKind::kCheckpointReadback, c.page + 1U);
  } else if (op == ActionKind::kCheckpointReadback) {
    CheckpointDone(c, actions);
  } else {
    CommitCompleted(c, actions);
  }
}

void Retry(ReceiverContext& c, ReceiverState state, const ReceiverEvent& e,
           ActionList& actions) {
  c.state = state;
  c.has_failed_state = false;
  if (c.phase == ReceiverPhase::kWriting) {
    c.write_left = kReceiverWriteRetries;
  }
  if (c.phase == ReceiverPhase::kSyncing) {
    c.sync_left = c.limits.sync;
  }
  if (state == ReceiverState::kStaging) {
    c.reply = ReplyKind::kNone;
    c.has_staging_deadline = false;
  }
  if (c.phase == ReceiverPhase::kCheckpoint) {
    if (e.checkpoint_valid) {
      CheckpointDone(c, actions);
    } else {
      Issue(c, actions, ActionKind::kCheckpointWrite, c.page + 1U);
    }
    return;
  }
  const bool paged = (c.operation == ActionKind::kSdWrite) ||
                     (c.operation == ActionKind::kSdSync) ||
                     (c.operation == ActionKind::kSdReadback);
  Issue(c, actions, c.operation, paged ? c.page : 0U);
}

void StartIdle(ReceiverContext& c, const ReceiverEvent& e,
               ActionList& actions) {
  if ((c.operation == ActionKind::kCloseIntent) || !e.ok || !e.has_session) {
    return;
  }
  if (!Transferable(e.size) || !e.fresh) {
    Emit(c, actions, ActionKind::kStartNack, 0U, 0U, 0U);
    return;
  }
  c.state = ReceiverState::kPrecheck;
  c.has_session = true;
  c.session = e.session;
  c.size = e.size;
  c.image = e.image;
  Issue(c, actions, ActionKind::kPrecheck, 0U);
}

void RepeatStart(ReceiverContext& c, const ReceiverEvent& e,
                 ActionList& actions) {
  if (!e.ok || !SameSession(c, e) || (e.size != c.size) ||
      !SameImage(e.image, c.image) || MatchesAttempt(c) || c.restoring ||
      c.has_radio_return) {
    return;
  }
  const bool active = (c.state == ReceiverState::kReceiving) ||
                      (c.state == ReceiverState::kStaging) ||
                      (c.state == ReceiverState::kWaitInstall);
  if (active) {
    const uint32_t last = PageCount(c.size) - 1U;
    Emit(c, actions, ActionKind::kStartAck,
         (c.pages_done < last) ? c.pages_done : last, 0U, 0U);
  } else if ((c.state == ReceiverState::kError) && c.has_failed_state &&
             (c.failed_state == ReceiverState::kPrecheck)) {
    Emit(c, actions, ActionKind::kStatusError, 0U, 0U, 0U);
  }
}

void Start(ReceiverContext& c, const ReceiverEvent& e, ActionList& actions) {
  if (c.state == ReceiverState::kIdle) {
    StartIdle(c, e, actions);
  } else if (StartSupersedes(c, e)) {
    ReceiverContext abandoned = MakeReceiverContext(c.limits);
    abandoned.ticket = c.ticket;
    abandoned.round_id = c.round_id;
    abandoned.radio_ticket = c.radio_ticket;
    c = abandoned;
    StartIdle(c, e, actions);
  } else {
    RepeatStart(c, e, actions);
  }
}

void Install(ReceiverContext& c, const ReceiverEvent& e, ActionList& actions) {
  if (!e.ok || (c.operation == ActionKind::kCloseIntent) || MatchesAttempt(c) ||
      c.restoring || c.has_radio_return) {
    return;
  }
  if (e.saved_result) {
    const bool replayable = (c.state == ReceiverState::kIdle) ||
                            (c.state == ReceiverState::kReceiving) ||
                            (c.state == ReceiverState::kWaitInstall) ||
                            (c.state == ReceiverState::kError);
    if (replayable && e.has_result_reason) {
      Emit(c, actions, ActionKind::kReplayResult, e.result_reason, 0U, 0U);
    }
    return;
  }
  if (!SameSession(c, e) || !SameImage(e.image, c.image)) {
    return;
  }
  if ((c.state == ReceiverState::kWaitInstall) && e.fresh) {
    Retire(c, false, 0U);
    c.state = ReceiverState::kVerifying;
    c.phase = ReceiverPhase::kNone;
    c.install_accepted = true;
    Issue(c, actions, ActionKind::kVerifyStaged, 0U);
  } else if ((c.state == ReceiverState::kError) && c.install_accepted) {
    Emit(c, actions, ActionKind::kStatusError, 0U, 0U, 0U);
  }
}

void Restore(ReceiverContext& c, const ReceiverEvent& e, ActionList& actions) {
  ReceiverContext fresh = MakeReceiverContext(c.limits);
  fresh.ticket = c.ticket;
  fresh.round_id = c.round_id;
  fresh.radio_ticket = c.radio_ticket;
  const bool advanced = AdvanceTicket(fresh.ticket) &&
                        AdvanceTicket(fresh.round_id) &&
                        AdvanceTicket(fresh.radio_ticket);
  if (!advanced) {
    Stop(c, actions);
    return;
  }
  if (e.ok && e.has_session && Transferable(e.size) &&
      PageIs(e.page, PageCount(e.size))) {
    fresh.state = ReceiverState::kWaitInstall;
    fresh.phase = ReceiverPhase::kWaitCommand;
    fresh.has_session = true;
    fresh.session = e.session;
    fresh.image = e.image;
    fresh.size = e.size;
    fresh.page = static_cast<uint32_t>(e.page) - 1U;
    fresh.pages_done = static_cast<uint32_t>(e.page);
  }
  c = fresh;
  if (e.saved_result) {
    Issue(c, actions, ActionKind::kCloseIntent, 0U);
  }
}

void Reset(ReceiverContext& c, ActionList& actions) {
  const ReceiverEvent init{};
  Restore(c, init, actions);
  c.state = ReceiverState::kStopped;
  Emit(c, actions, ActionKind::kBoot, 0U, 0U, 0U);
}

void ErrorEvent(ReceiverContext& c, const ReceiverEvent& e,
                ActionList& actions) {
  if (c.restoring || MatchesAttempt(c)) {
    return;
  }
  if (c.has_radio_return) {
    if ((e.kind == ReceiverEventKind::kRetry) &&
        AdvanceTicket(c.radio_ticket)) {
      BeginRx(c, actions);
    }
    return;
  }
  const bool resumable = ((e.kind == ReceiverEventKind::kResume) ||
                          (e.kind == ReceiverEventKind::kAbort)) &&
                         !c.install_accepted;
  if (resumable) {
    if (e.ok) {
      Restore(c, e, actions);
    } else {
      const ReceiverEvent init{};
      Restore(c, init, actions);
      Emit(c, actions, ActionKind::kClearSession, 0U, 0U, 0U);
    }
  } else if ((e.kind == ReceiverEventKind::kRetry) && e.ok &&
             c.has_failed_state) {
    Retry(c, c.failed_state, e, actions);
  }
}

void TicketedEvent(ReceiverContext& c, const ReceiverEvent& e,
                   ActionList& actions) {
  if (e.ticket != c.ticket) {
    return;
  }
  const bool done = e.kind == ReceiverEventKind::kOpDone;
  if (done && (c.operation == ActionKind::kCloseIntent)) {
    c.operation = ActionKind::kNone;
    return;
  }
  const bool operating = (c.state == ReceiverState::kPrecheck) ||
                         (c.state == ReceiverState::kStaging) ||
                         (c.state == ReceiverState::kVerifying) ||
                         (c.state == ReceiverState::kCommitting);
  if (operating && done) {
    Completed(c, e, actions);
  } else if ((c.state == ReceiverState::kRebooting) &&
             (e.kind == ReceiverEventKind::kResetFailed) &&
             (c.operation == ActionKind::kSoftwareReset)) {
    Issue(c, actions, ActionKind::kWatchdogReset, 0U);
  }
}

void StartAckSent(ReceiverContext& c, const ReceiverEvent& e) {
  if (!c.has_round && SameSession(c, e) && SameImage(c.image, e.image)) {
    c.has_round_floor = true;
    c.round_floor = e.now - c.limits.launch_tolerance;
  }
}

bool BoundFor(const ReceiverLimits& l, ActionKind kind, uint32_t& bound) {
  if (kind == ActionKind::kPrecheck) {
    bound = l.negotiation_time;
  } else if (kind == ActionKind::kSdWrite) {
    bound = l.write_time;
  } else if (kind == ActionKind::kSdSync) {
    bound = l.sync_time;
  } else if (kind == ActionKind::kCheckpointWrite) {
    bound = l.checkpoint_time;
  } else if (kind == ActionKind::kVerifyStaged) {
    bound = kVerifyBoundMs;
  } else if ((kind == ActionKind::kVerifiedWrite) ||
             (kind == ActionKind::kInstallWrite)) {
    bound = kCommitBoundMs;
  } else if (kind == ActionKind::kSoftwareReset) {
    bound = kResetBoundMs;
  } else {
    return false;
  }
  return true;
}

bool ReadbackBound(const ReceiverLimits& l, ActionKind kind, uint32_t& bound) {
  if (kind == ActionKind::kSdReadback) {
    bound = l.sync_time;
  } else if (kind == ActionKind::kCheckpointReadback) {
    bound = l.checkpoint_time;
  } else if (kind == ActionKind::kInstallReadback) {
    bound = kCommitBoundMs;
  } else {
    return false;
  }
  return true;
}

void StampOperation(ReceiverContext& c, const ReceiverContext& previous,
                    uint32_t now) {
  if ((c.operation == ActionKind::kNone) || (c.ticket == previous.ticket)) {
    return;
  }
  bool has_deadline = false;
  uint32_t deadline = 0U;
  uint32_t bound = 0U;
  if (BoundFor(c.limits, c.operation, bound)) {
    has_deadline = true;
    deadline = now + bound;
  }
  if (ReadbackBound(c.limits, c.operation, bound)) {
    const bool fresh = previous.state == ReceiverState::kError;
    has_deadline = fresh || previous.has_operation_deadline;
    deadline = fresh ? (now + bound) : previous.operation_deadline;
  }
  if (c.state == ReceiverState::kStaging) {
    if (previous.state != ReceiverState::kStaging) {
      c.has_staging_deadline = true;
      c.staging_deadline = now + StagingBudget(c.limits);
    }
    if (has_deadline && c.has_staging_deadline &&
        TimeBefore(c.staging_deadline, deadline)) {
      deadline = c.staging_deadline;
    }
  } else {
    c.has_staging_deadline = false;
    c.staging_deadline = 0U;
  }
  c.has_operation_deadline = has_deadline;
  c.operation_deadline = has_deadline ? deadline : 0U;
}

FotaStatus Dispatch(ReceiverContext& c, const ReceiverEvent& e,
                    ActionList& actions) {
  switch (e.kind) {
    case ReceiverEventKind::kReset:
      Reset(c, actions);
      return FotaStatus::kOk;
    case ReceiverEventKind::kInit:
      Restore(c, e, actions);
      return FotaStatus::kOk;
    case ReceiverEventKind::kStart:
      Start(c, e, actions);
      return FotaStatus::kOk;
    case ReceiverEventKind::kInstall:
      Install(c, e, actions);
      return FotaStatus::kOk;
    case ReceiverEventKind::kFragment:
      Fragment(c, e, actions);
      return FotaStatus::kOk;
    case ReceiverEventKind::kPageTimeout:
    case ReceiverEventKind::kReplyDue:
      Due(c, e, actions);
      return FotaStatus::kOk;
    case ReceiverEventKind::kTxDone:
    case ReceiverEventKind::kTxFailed:
    case ReceiverEventKind::kTxTimeout:
    case ReceiverEventKind::kRxReady:
    case ReceiverEventKind::kRxRecoveryFailed:
      RadioEvent(c, e, actions);
      return FotaStatus::kOk;
    case ReceiverEventKind::kStartAckSent:
      StartAckSent(c, e);
      return FotaStatus::kOk;
    case ReceiverEventKind::kRetryExhausted:
    case ReceiverEventKind::kOpDone:
    case ReceiverEventKind::kResetFailed:
    case ReceiverEventKind::kRetry:
    case ReceiverEventKind::kResume:
    case ReceiverEventKind::kAbort:
      if (c.state == ReceiverState::kError) {
        ErrorEvent(c, e, actions);
      } else {
        TicketedEvent(c, e, actions);
      }
      return FotaStatus::kOk;
  }
  return FotaStatus::kInvalidArgument;
}

}  // namespace

ReceiverLimits DefaultReceiverLimits() {
  return ReceiverLimits{static_cast<uint8_t>(kReceiverReceiveRetries),
                        static_cast<uint8_t>(kReceiverSyncRetries),
                        kReceiverWriteTimeMs,
                        kReceiverSyncTimeMs,
                        kReceiverCheckpointTimeMs,
                        kReceiverNegotiationTimeMs,
                        kReceiverLaunchToleranceMs};
}

ReceiverContext MakeReceiverContext(const ReceiverLimits& limits) {
  ReceiverContext c{};
  c.limits = limits;
  return c;
}

bool StartSupersedes(const ReceiverContext& c, const ReceiverEvent& e) {
  return (c.state == ReceiverState::kReceiving) &&
         (c.phase == ReceiverPhase::kWaitRound) &&
         (c.operation == ActionKind::kWaitPage) && !c.has_round &&
         !c.restoring && !c.has_radio_return && c.has_session && e.ok &&
         e.has_session && (e.session > c.session) && Transferable(e.size) &&
         e.fresh;
}

FotaStatus StepReceiver(ReceiverContext& context, const ReceiverEvent& event,
                        ActionList& actions) {
  actions.Clear();
  ReceiverContext next = context;
  const FotaStatus status = Dispatch(next, event, actions);
  if (status != FotaStatus::kOk) {
    actions.Clear();
    return status;
  }
  StampOperation(next, context, event.now);
  context = next;
  return FotaStatus::kOk;
}

}  // namespace fota
