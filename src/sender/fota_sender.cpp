#include "sender/fota_sender.h"

#include "protocol_constants.h"

namespace fota {
namespace {

using namespace config;

bool InvalidKind(SenderEventKind kind) {
  return static_cast<uint8_t>(kind) >
         static_cast<uint8_t>(SenderEventKind::kAbort);
}

uint32_t WindowIndex(const SenderContext& c) {
  return (c.page * kWindowsPerPage) + c.window;
}

void Fail(SenderContext& c, SenderReason reason) {
  const bool final_page = (reason == SenderReason::kPageFailed) &&
                          ((c.page + 1U) == PageCount(c.size));
  c.state = SenderState::kError;
  c.reason = reason;
  c.exhausted = SenderReason::kNone;
  c.needs_reconciliation = (reason == SenderReason::kOutcomeUnknown) ||
                           (reason == SenderReason::kStorage) || final_page;
  c.final_ack_exhausted = final_page;
}

void Issue(SenderContext& c, ActionList& actions, ActionKind kind,
           uint32_t arg0, uint32_t arg1) {
  if (!AdvanceTicket(c.ticket)) {
    Fail(c, SenderReason::kCounterExhausted);
    return;
  }
  c.operation = kind;
  if (!actions.Push(kind, arg0, arg1, c.ticket)) {
    Fail(c, SenderReason::kInvariantViolated);
  }
}

void IssueSimple(SenderContext& c, ActionList& actions, ActionKind kind) {
  Issue(c, actions, kind, 0U, 0U);
}

void Start(SenderContext& c, ActionList& actions, uint32_t size,
           uint32_t session) {
  const uint32_t ticket = c.ticket;
  c = MakeSenderContext(c.limits);
  c.state = SenderState::kStarting;
  c.has_session = true;
  c.session = session;
  c.size = size;
  c.start_left = c.limits.start;
  c.ticket = ticket;
  IssueSimple(c, actions, ActionKind::kAllocateSession);
}

void Send(SenderContext& c, ActionList& actions, uint32_t mask) {
  c.state = SenderState::kSending;
  c.pending = mask;
  Issue(c, actions, ActionKind::kSendRound, WindowIndex(c), mask);
}

void Exhaust(SenderContext& c, ActionList& actions, SenderReason reason) {
  c.exhausted = reason;
  IssueSimple(c, actions, ActionKind::kRetryExhausted);
}

bool SameSession(const SenderContext& c, const SenderEvent& e) {
  return e.has_session && c.has_session && (e.session == c.session);
}

void SessionAllocated(SenderContext& c, const SenderEvent& e,
                      ActionList& actions) {
  if ((e.kind != SenderEventKind::kSessionSaved) || (e.ticket != c.ticket)) {
    return;
  }
  if (e.ok) {
    IssueSimple(c, actions, ActionKind::kSendStart);
  } else {
    Fail(c, SenderReason::kStorage);
  }
}

void StartingReply(SenderContext& c, const SenderEvent& e,
                   ActionList& actions) {
  if (!SameSession(c, e)) {
    return;
  }
  if ((e.kind == SenderEventKind::kStartAck) && (e.page >= 0) &&
      (static_cast<uint32_t>(e.page) < PageCount(c.size))) {
    c.page = static_cast<uint32_t>(e.page);
    c.pages_done = c.page;
    c.page_left = c.limits.page;
    c.window = 0U;
    Send(c, actions, kWindowMask);
  } else if ((e.kind == SenderEventKind::kStatusError) && e.ok) {
    Fail(c, SenderReason::kRemoteError);
  } else if (e.kind == SenderEventKind::kStartNack) {
    Fail(c, SenderReason::kStartRejected);
  }
}

void StartingTimeout(SenderContext& c, const SenderEvent& e,
                     ActionList& actions) {
  if ((e.kind != SenderEventKind::kStartTimeout) || (e.ticket != c.ticket)) {
    return;
  }
  if (c.start_left != 0U) {
    --c.start_left;
    IssueSimple(c, actions, ActionKind::kSendStart);
  } else {
    Exhaust(c, actions, SenderReason::kStartTimeout);
  }
}

void Starting(SenderContext& c, const SenderEvent& e, ActionList& actions) {
  if (c.operation == ActionKind::kAllocateSession) {
    SessionAllocated(c, e, actions);
  } else if ((e.kind == SenderEventKind::kStartAck) ||
             (e.kind == SenderEventKind::kStatusError) ||
             (e.kind == SenderEventKind::kStartNack)) {
    StartingReply(c, e, actions);
  } else {
    StartingTimeout(c, e, actions);
  }
}

void Sending(SenderContext& c, const SenderEvent& e, ActionList& actions) {
  if ((e.ticket == c.ticket) && (e.kind == SenderEventKind::kPageSent)) {
    c.state = SenderState::kWaitAck;
    c.pending = 0U;
    IssueSimple(c, actions, ActionKind::kWaitAck);
  }
}

void Acknowledged(SenderContext& c, ActionList& actions) {
  if ((c.window + 1U) < kWindowsPerPage) {
    ++c.window;
    Send(c, actions, kWindowMask);
    return;
  }
  const uint32_t done = c.page + 1U;
  if (done == PageCount(c.size)) {
    c.pages_done = done;
    c.state = SenderState::kRequestInstall;
    IssueSimple(c, actions, ActionKind::kSaveInstall);
    return;
  }
  c.page = done;
  c.pages_done = done;
  c.page_left = c.limits.page;
  c.window = 0U;
  Send(c, actions, kWindowMask);
}

void WaitingAck(SenderContext& c, const SenderEvent& e, ActionList& actions) {
  const bool same_session = SameSession(c, e);
  const bool page_matches = e.page >= 0;
  if ((e.kind == SenderEventKind::kStatusError) && same_session &&
      page_matches && (static_cast<uint32_t>(e.page) == c.page) && e.ok) {
    Fail(c, SenderReason::kRemoteError);
    return;
  }
  if ((c.operation != ActionKind::kWaitAck) || (e.ticket != c.ticket)) {
    return;
  }
  const bool window_matches = same_session && page_matches &&
                              (static_cast<uint32_t>(e.page) == WindowIndex(c));
  uint32_t mask = 0U;
  if ((e.kind == SenderEventKind::kPageAck) && window_matches &&
      (e.mask == 0U)) {
    Acknowledged(c, actions);
    return;
  }
  if ((e.kind == SenderEventKind::kPageNack) && window_matches &&
      (kWindowsPerPage == 1U) && (e.mask > 0U) && (e.mask <= kWindowMask)) {
    mask = e.mask;
  } else if (e.kind == SenderEventKind::kAckTimeout) {
    mask = kWindowMask;
  } else {
    return;
  }
  if (c.page_left != 0U) {
    --c.page_left;
    Send(c, actions, mask);
  } else {
    Exhaust(c, actions, SenderReason::kPageFailed);
  }
}

void Requesting(SenderContext& c, const SenderEvent& e, ActionList& actions) {
  if ((e.kind == SenderEventKind::kResultTimeout) && c.request_present &&
      TimeAtOrAfter(e.now, c.deadline)) {
    Fail(c, SenderReason::kOutcomeUnknown);
    return;
  }
  if (e.ticket != c.ticket) {
    return;
  }
  if (c.operation == ActionKind::kSaveInstall) {
    if ((e.kind == SenderEventKind::kInstallSaved) && e.has_packet &&
        TimeBefore(e.now, e.deadline)) {
      c.request_present = true;
      c.deadline = e.deadline;
      IssueSimple(c, actions, ActionKind::kFirstInstall);
    } else if (e.kind == SenderEventKind::kInstallSaveFailed) {
      Fail(c, SenderReason::kStorage);
    }
    return;
  }
  const bool transmitted = (e.kind == SenderEventKind::kInstallTxDone) ||
                           (e.kind == SenderEventKind::kInstallTxFailed);
  if ((c.operation == ActionKind::kFirstInstall) && transmitted) {
    c.state = SenderState::kWaitResult;
  }
}

void ResultSaved(SenderContext& c, const SenderEvent& e, ActionList& actions) {
  if (e.ticket != c.ticket) {
    return;
  }
  if (e.kind == SenderEventKind::kResultSaved) {
    c.request_present = false;
    if (e.terminal == TerminalResult::kSuccess) {
      c.state = SenderState::kIdle;
      c.confirmed = true;
      if (!actions.Push(ActionKind::kRecordSuccess, 0U, 0U, 0U)) {
        Fail(c, SenderReason::kInvariantViolated);
      }
    } else {
      Fail(c, SenderReason::kInstallError);
    }
  } else if (e.kind == SenderEventKind::kResultSaveFailed) {
    Fail(c, SenderReason::kStorage);
  }
}

void TerminalStatus(SenderContext& c, const SenderEvent& e,
                    ActionList& actions) {
  const bool terminal = (e.kind == SenderEventKind::kStatusSuccess) ||
                        (e.kind == SenderEventKind::kStatusError);
  if (terminal && e.ok && SameSession(c, e) && c.request_present &&
      e.has_packet && TimeBefore(e.now, c.deadline)) {
    c.result_present = true;
    IssueSimple(c, actions, ActionKind::kSaveResult);
  }
}

void WaitingResult(SenderContext& c, const SenderEvent& e,
                   ActionList& actions) {
  if (c.operation == ActionKind::kSaveResult) {
    ResultSaved(c, e, actions);
  } else if ((e.kind == SenderEventKind::kStatusSuccess) ||
             (e.kind == SenderEventKind::kStatusError)) {
    TerminalStatus(c, e, actions);
  } else if ((e.kind == SenderEventKind::kResultTimeout) &&
             TimeAtOrAfter(e.now, c.deadline)) {
    Fail(c, SenderReason::kOutcomeUnknown);
  } else if ((e.kind == SenderEventKind::kPollDue) && (e.ticket == c.ticket) &&
             TimeBefore(e.now, c.deadline) && c.request_present) {
    IssueSimple(c, actions, ActionKind::kPollInstall);
  }
}

void Restore(SenderContext& c, const SenderEvent& e) {
  uint32_t ticket = c.ticket;
  const bool advanced = AdvanceTicket(ticket);
  c = MakeSenderContext(c.limits);
  c.ticket = ticket;
  c.has_session = e.has_session;
  c.session = e.session;
  c.size = e.size;
  c.request_present = e.has_packet;
  c.confirmed = e.terminal == TerminalResult::kSuccess;
  if (!advanced) {
    Fail(c, SenderReason::kCounterExhausted);
  } else if (!e.ok) {
    Fail(c, SenderReason::kStorage);
  } else if (e.has_packet) {
    Fail(c, SenderReason::kOutcomeUnknown);
  } else if (e.terminal == TerminalResult::kError) {
    Fail(c, SenderReason::kInstallError);
  }
}

bool RestartableReason(SenderReason reason) {
  return (reason == SenderReason::kStartTimeout) ||
         (reason == SenderReason::kStartRejected) ||
         (reason == SenderReason::kPageFailed) ||
         (reason == SenderReason::kRemoteError);
}

void Retry(SenderContext& c, const SenderEvent& e, ActionList& actions) {
  if ((c.reason == SenderReason::kOutcomeUnknown) && c.request_present &&
      e.ok) {
    if (TimeBefore(e.now, e.deadline)) {
      c.state = SenderState::kWaitResult;
      c.deadline = e.deadline;
      c.reason = SenderReason::kNone;
      c.needs_reconciliation = false;
      IssueSimple(c, actions, ActionKind::kFirstInstall);
    }
  } else if (c.final_ack_exhausted) {
    if (e.ok && !c.request_present && c.has_session) {
      c.state = SenderState::kStarting;
      c.start_left = c.limits.start;
      c.reason = SenderReason::kNone;
      c.needs_reconciliation = false;
      c.final_ack_exhausted = false;
      IssueSimple(c, actions, ActionKind::kSendStart);
    }
  } else if (RestartableReason(c.reason) && !c.request_present &&
             !c.needs_reconciliation && e.ok && Transferable(e.size) &&
             e.has_session && c.has_session && (e.session > c.session)) {
    Start(c, actions, e.size, e.session);
  }
}

void Idle(SenderContext& c, const SenderEvent& e, ActionList& actions) {
  if (e.kind != SenderEventKind::kStartUpdate) {
    return;
  }
  if (!Transferable(e.size) || !e.has_session) {
    Fail(c, SenderReason::kInvalidFile);
  } else {
    Start(c, actions, e.size, e.session);
  }
}

void ErrorState(SenderContext& c, const SenderEvent& e, ActionList& actions) {
  if (e.kind == SenderEventKind::kRetry) {
    Retry(c, e, actions);
  } else if ((e.kind == SenderEventKind::kAbort) && !c.request_present &&
             (c.reason != SenderReason::kStorage)) {
    const uint32_t ticket = c.ticket;
    c = MakeSenderContext(c.limits);
    c.ticket = ticket;
  }
}

FotaStatus Dispatch(SenderContext& c, const SenderEvent& e,
                    ActionList& actions) {
  switch (c.state) {
    case SenderState::kIdle:
      Idle(c, e, actions);
      return FotaStatus::kOk;
    case SenderState::kStarting:
      Starting(c, e, actions);
      return FotaStatus::kOk;
    case SenderState::kSending:
      Sending(c, e, actions);
      return FotaStatus::kOk;
    case SenderState::kWaitAck:
      WaitingAck(c, e, actions);
      return FotaStatus::kOk;
    case SenderState::kRequestInstall:
      Requesting(c, e, actions);
      return FotaStatus::kOk;
    case SenderState::kWaitResult:
      WaitingResult(c, e, actions);
      return FotaStatus::kOk;
    case SenderState::kError:
      ErrorState(c, e, actions);
      return FotaStatus::kOk;
  }
  return FotaStatus::kInvalidState;
}

}  // namespace

SenderLimits DefaultSenderLimits() {
  return SenderLimits{static_cast<uint8_t>(kSenderStartRetries),
                      static_cast<uint8_t>(kSenderFragmentRetries),
                      static_cast<uint8_t>(kSenderPageRetries)};
}

SenderContext MakeSenderContext(const SenderLimits& limits) {
  SenderContext c{};
  c.limits = limits;
  c.state = SenderState::kIdle;
  c.exhausted = SenderReason::kNone;
  c.reason = SenderReason::kNone;
  c.operation = ActionKind::kNone;
  return c;
}

FotaStatus StepSender(SenderContext& context, const SenderEvent& event,
                      ActionList& actions) {
  actions.Clear();
  if (InvalidKind(event.kind)) {
    return FotaStatus::kInvalidArgument;
  }
  SenderContext next = context;
  FotaStatus status = FotaStatus::kOk;
  if (event.kind == SenderEventKind::kInit) {
    Restore(next, event);
  } else if (next.exhausted != SenderReason::kNone) {
    if ((event.kind == SenderEventKind::kRetryExhausted) &&
        (event.ticket == next.ticket)) {
      Fail(next, next.exhausted);
    }
  } else {
    status = Dispatch(next, event, actions);
  }
  if (status == FotaStatus::kOk) {
    context = next;
  } else {
    actions.Clear();
  }
  return status;
}

}  // namespace fota
