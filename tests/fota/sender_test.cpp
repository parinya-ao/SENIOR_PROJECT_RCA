#include <assert.h>
#include <stdio.h>
#include <string.h>

#include "sender/fota_sender.h"
#include "trace_names.h"

namespace {
using namespace fota;
using fota_test::Tokens;

constexpr const char* kStates[] = {"idle",     "starting",        "sending",
                                   "wait_ack", "request_install", "wait_result",
                                   "error"};
constexpr const char* kKinds[] = {"init",
                                  "start_update",
                                  "session_saved",
                                  "install_saved",
                                  "install_save_failed",
                                  "install_tx_done",
                                  "install_tx_failed",
                                  "poll_due",
                                  "result_saved",
                                  "result_save_failed",
                                  "start_ack",
                                  "start_nack",
                                  "start_timeout",
                                  "fragment_sent",
                                  "fragment_failed",
                                  "page_sent",
                                  "page_ack",
                                  "page_nack",
                                  "ack_timeout",
                                  "status_success",
                                  "status_error",
                                  "result_timeout",
                                  "retry_exhausted",
                                  "retry",
                                  "abort"};
constexpr const char* kReasons[] = {"-",
                                    "invalid_file",
                                    "storage",
                                    "remote_error",
                                    "start_rejected",
                                    "start_timeout",
                                    "page_failed",
                                    "outcomeUnknown",
                                    "install_error"};

struct Row {
  SenderEvent event;
  SenderContext expected;
  ActionList actions;
};

void ParseEvent(char* text, SenderEvent& e) {
  Tokens in(text);
  e.kind = static_cast<SenderEventKind>(fota_test::IndexOf(kKinds, in.Word()));
  e.has_session = in.Flag();
  e.session = in.Unsigned();
  e.size = in.Unsigned();
  e.page = static_cast<int32_t>(in.Signed());
  e.mask = in.Unsigned();
  e.ticket = fota_test::TicketFromSigned(in.Signed());
  e.ok = in.Flag();
  e.has_packet = in.Flag();
  e.now = in.Unsigned();
  e.deadline = in.Unsigned();
  e.terminal = static_cast<TerminalResult>(in.Signed());
}

void ParseContext(char* text, SenderContext& e) {
  Tokens in(text);
  e.state = static_cast<SenderState>(fota_test::IndexOf(kStates, in.Word()));
  e.has_session = in.Flag();
  e.session = in.Unsigned();
  e.size = in.Unsigned();
  e.page = in.Unsigned();
  e.pages_done = in.Unsigned();
  e.pending = in.Unsigned();
  e.start_left = in.Unsigned();
  e.page_left = in.Unsigned();
  e.ticket = in.Unsigned();
  e.exhausted =
      static_cast<SenderReason>(fota_test::IndexOf(kReasons, in.Word()));
  e.reason = static_cast<SenderReason>(fota_test::IndexOf(kReasons, in.Word()));
  e.confirmed = in.Flag();
  e.needs_reconciliation = in.Flag();
  e.operation = fota_test::ParseAction(in.Word());
  e.request_present = in.Flag();
  e.deadline = in.Unsigned();
  e.final_ack_exhausted = in.Flag();
  e.window = in.Unsigned();
}

bool ParseRow(char* line, Row& row) {
  char* first = strstr(line, " | ");
  char* second = (first == nullptr) ? nullptr : strstr(first + 3, " | ");
  if (second == nullptr) {
    return false;
  }
  *first = '\0';
  *second = '\0';
  ParseEvent(line, row.event);
  ParseContext(first + 3, row.expected);
  return fota_test::ParseActions(second + 3, row.actions);
}

bool SameContext(const SenderContext& a, const SenderContext& b) {
  return a.state == b.state && a.has_session == b.has_session &&
         a.session == b.session && a.size == b.size && a.page == b.page &&
         a.pages_done == b.pages_done && a.pending == b.pending &&
         a.start_left == b.start_left && a.page_left == b.page_left &&
         a.ticket == b.ticket && a.exhausted == b.exhausted &&
         a.reason == b.reason && a.confirmed == b.confirmed &&
         a.needs_reconciliation == b.needs_reconciliation &&
         a.operation == b.operation && a.request_present == b.request_present &&
         a.deadline == b.deadline &&
         a.final_ack_exhausted == b.final_ack_exhausted && a.window == b.window;
}

void ReplayReferenceTrace() {
  FILE* file = fopen("tests/fota/vectors/sender_trace.txt", "r");
  assert(file != nullptr);
  char line[512];
  SenderContext context{};
  unsigned long steps = 0UL;
  unsigned long number = 0UL;
  while (fgets(line, sizeof line, file) != nullptr) {
    ++number;
    char* terminator = strpbrk(line, "\r\n");
    if (terminator != nullptr) {
      *terminator = '\0';
    }
    if (strncmp(line, "TRACE", 5) == 0) {
      Tokens in(line);
      (void)in.Word();
      const uint8_t start = static_cast<uint8_t>(in.Unsigned());
      const uint8_t fragment = static_cast<uint8_t>(in.Unsigned());
      const uint8_t page = static_cast<uint8_t>(in.Unsigned());
      context = MakeSenderContext(SenderLimits{start, fragment, page});
      continue;
    }
    Row row{};
    char original[512];
    memcpy(original, line, sizeof original);
    if (!ParseRow(line, row)) {
      fprintf(stderr, "unparsable trace line %lu: %s\n", number, original);
      assert(false);
    }
    ActionList actions{};
    assert(StepSender(context, row.event, actions) == FotaStatus::kOk);
    if (!SameContext(context, row.expected) ||
        !fota_test::SameActions(actions, row.actions)) {
      fprintf(stderr, "divergence at trace line %lu\n", number);
      assert(false);
    }
    ++steps;
  }
  fclose(file);
  assert(steps > 2000UL);
}

void DefaultLimitsComeFromConfig() {
  const SenderLimits limits = DefaultSenderLimits();
  assert(limits.start == config::kSenderStartRetries);
  assert(limits.fragment == config::kSenderFragmentRetries);
  assert(limits.page == config::kSenderPageRetries);
}

void TicketExhaustionFailsSafely() {
  SenderContext context = MakeSenderContext(DefaultSenderLimits());
  context.ticket = kNoTicket - 1U;
  SenderEvent event{};
  event.kind = SenderEventKind::kStartUpdate;
  event.has_session = true;
  event.session = 1U;
  event.size = 512U;
  ActionList actions{};
  assert(StepSender(context, event, actions) == FotaStatus::kOk);
  assert(context.state == SenderState::kError);
  assert(context.reason == SenderReason::kCounterExhausted);
  assert(actions.count == 0U);
}
}  // namespace

int main() {
  DefaultLimitsComeFromConfig();
  ReplayReferenceTrace();
  TicketExhaustionFailsSafely();
  return 0;
}
