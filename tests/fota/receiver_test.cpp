#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "receiver/app/fota_receiver.h"
#include "trace_names.h"

namespace {
using namespace fota;
using fota_test::Tokens;

constexpr const char* kStates[] = {
    "idle",      "precheck",   "receiving", "staging", "wait_install",
    "verifying", "committing", "rebooting", "error",   "stopped"};
constexpr const char* kPhases[] = {"-",
                                   "wait_round",
                                   "collect_fragments",
                                   "wait_reply_window",
                                   "sending_reply",
                                   "wait_command",
                                   "writing",
                                   "syncing",
                                   "checkpoint",
                                   "ready",
                                   "commit_pending"};
constexpr const char* kKinds[] = {"init",
                                  "start",
                                  "fragment",
                                  "page_timeout",
                                  "reply_due",
                                  "install",
                                  "tx_done",
                                  "tx_failed",
                                  "tx_timeout",
                                  "rx_ready",
                                  "rx_recovery_failed",
                                  "start_ack_sent",
                                  "retry_exhausted",
                                  "op_done",
                                  "reset_failed",
                                  "reset",
                                  "retry",
                                  "resume",
                                  "abort"};
constexpr const char* kReplies[] = {"-", "reply_due", "page_timeout"};

struct Row {
  ReceiverEvent event;
  ReceiverContext expected;
  ActionList actions;
};

ImageId MakeImage(long long token) {
  ImageId image{};
  image.bytes[0] = static_cast<uint8_t>(token);
  return image;
}

uint32_t Opt32(long long value) {
  return (value < 0) ? 0U : static_cast<uint32_t>(value);
}

void ReadRound(Tokens& in, bool& has, Round& round) {
  has = in.Flag();
  round.page = in.Unsigned();
  round.start = in.Unsigned();
  round.opens = in.Unsigned();
  round.latest = in.Unsigned();
  const long long closes = in.Signed();
  round.has_closes = closes >= 0;
  round.closes = Opt32(closes);
  round.window = in.Unsigned();
}

void ParseEvent(char* text, ReceiverEvent& e) {
  Tokens in(text);
  e.kind =
      static_cast<ReceiverEventKind>(fota_test::IndexOf(kKinds, in.Word()));
  e.has_session = in.Flag();
  e.session = in.Unsigned();
  e.size = in.Unsigned();
  e.page = static_cast<int32_t>(in.Signed());
  e.fragment = static_cast<int32_t>(in.Signed());
  e.length = in.Unsigned();
  e.ticket = fota_test::TicketFromSigned(in.Signed());
  e.ok = in.Flag();
  e.fresh = in.Flag();
  e.now = in.Unsigned();
  ReadRound(in, e.has_round, e.round);
  e.saved_result = in.Flag();
  e.image = MakeImage(in.Signed());
  e.radio_ready = in.Flag();
  e.retryable = in.Flag();
  e.checkpoint_valid = in.Flag();
  const long long reason = in.Signed();
  e.has_result_reason = reason >= 0;
  e.result_reason = Opt32(reason);
}

void ReadOptional(Tokens& in, bool& has, uint32_t& value) {
  const long long raw = in.Signed();
  has = raw >= 0;
  value = Opt32(raw);
}

void ReadState(const char* name, bool& has, ReceiverState& state) {
  has = strcmp(name, "-") != 0;
  state = has ? static_cast<ReceiverState>(fota_test::IndexOf(kStates, name))
              : ReceiverState::kIdle;
}

void ParseContext(char* text, ReceiverContext& c) {
  Tokens in(text);
  c.state = static_cast<ReceiverState>(fota_test::IndexOf(kStates, in.Word()));
  c.phase = static_cast<ReceiverPhase>(fota_test::IndexOf(kPhases, in.Word()));
  c.has_session = in.Flag();
  c.session = in.Unsigned();
  c.size = in.Unsigned();
  c.page = in.Unsigned();
  c.resume_page = in.Unsigned();
  c.pages_done = in.Unsigned();
  c.mask = in.Unsigned();
  c.receive_left = in.Unsigned();
  c.write_left = in.Unsigned();
  c.sync_left = in.Unsigned();
  c.ticket = in.Unsigned();
  c.operation = fota_test::ParseAction(in.Word());
  ReadState(in.Word(), c.has_failed_state, c.failed_state);
  ReadRound(in, c.has_round, c.round);
  c.round_id = in.Unsigned();
  ReadOptional(in, c.has_round_floor, c.round_floor);
  c.reply = static_cast<ReplyKind>(fota_test::IndexOf(kReplies, in.Word()));
  c.reply_mask = in.Unsigned();
  c.radio_ticket = in.Unsigned();
  c.restoring = in.Flag();
  ReadOptional(in, c.has_tx_end, c.tx_end);
  ReadState(in.Word(), c.has_radio_return, c.radio_return);
  c.image = MakeImage(in.Signed());
  ReadOptional(in, c.has_operation_deadline, c.operation_deadline);
  ReadOptional(in, c.has_staging_deadline, c.staging_deadline);
  c.install_accepted = in.Flag();
}

bool SameRound(bool has_a, const Round& a, bool has_b, const Round& b) {
  if (has_a != has_b) {
    return false;
  }
  if (!has_a) {
    return true;
  }
  return a.page == b.page && a.start == b.start && a.opens == b.opens &&
         a.latest == b.latest && a.has_closes == b.has_closes &&
         (!a.has_closes || a.closes == b.closes) && a.window == b.window;
}

bool SameOptional(bool has_a, uint32_t a, bool has_b, uint32_t b) {
  return (has_a == has_b) && (!has_a || (a == b));
}

bool SameContext(const ReceiverContext& a, const ReceiverContext& b) {
  const bool identity = a.state == b.state && a.phase == b.phase &&
                        a.has_session == b.has_session &&
                        (!a.has_session || a.session == b.session) &&
                        a.size == b.size && a.page == b.page &&
                        a.resume_page == b.resume_page &&
                        a.pages_done == b.pages_done && a.mask == b.mask;
  const bool counters =
      a.receive_left == b.receive_left && a.write_left == b.write_left &&
      a.sync_left == b.sync_left && a.ticket == b.ticket &&
      a.operation == b.operation && a.round_id == b.round_id &&
      a.reply == b.reply && a.reply_mask == b.reply_mask &&
      a.radio_ticket == b.radio_ticket && a.restoring == b.restoring &&
      a.install_accepted == b.install_accepted;
  const bool optionals =
      a.has_failed_state == b.has_failed_state &&
      (!a.has_failed_state || a.failed_state == b.failed_state) &&
      a.has_radio_return == b.has_radio_return &&
      (!a.has_radio_return || a.radio_return == b.radio_return) &&
      SameOptional(a.has_round_floor, a.round_floor, b.has_round_floor,
                   b.round_floor) &&
      SameOptional(a.has_tx_end, a.tx_end, b.has_tx_end, b.tx_end) &&
      SameOptional(a.has_operation_deadline, a.operation_deadline,
                   b.has_operation_deadline, b.operation_deadline) &&
      SameOptional(a.has_staging_deadline, a.staging_deadline,
                   b.has_staging_deadline, b.staging_deadline);
  return identity && counters && optionals &&
         SameRound(a.has_round, a.round, b.has_round, b.round) &&
         memcmp(a.image.bytes, b.image.bytes, kImageIdBytes) == 0;
}

bool ParseRow(char* line, Row& row) {
  char* first = strstr(line, " | ");
  if (first == nullptr) {
    return false;
  }
  *first = '\0';
  char* second = strstr(first + 3, " | ");
  if (second == nullptr) {
    return false;
  }
  *second = '\0';
  ParseEvent(line, row.event);
  ParseContext(first + 3, row.expected);
  return fota_test::ParseActions(second + 3, row.actions);
}

ReceiverLimits ParseLimits(char* text) {
  Tokens in(text);
  (void)in.Word();
  ReceiverLimits limits{};
  limits.receive = static_cast<uint8_t>(in.Unsigned());
  limits.sync = static_cast<uint8_t>(in.Unsigned());
  limits.write_time = in.Unsigned();
  limits.sync_time = in.Unsigned();
  limits.checkpoint_time = in.Unsigned();
  limits.negotiation_time = in.Unsigned();
  limits.launch_tolerance = in.Unsigned();
  return limits;
}

void ReplayReferenceTrace() {
  FILE* file = fopen("tests/fota/vectors/receiver_trace.txt", "r");
  assert(file != nullptr);
  char line[1024];
  ReceiverContext context{};
  unsigned long steps = 0UL;
  unsigned long number = 0UL;
  while (fgets(line, sizeof line, file) != nullptr) {
    ++number;
    char* terminator = strpbrk(line, "\r\n");
    if (terminator != nullptr) {
      *terminator = '\0';
    }
    if (strncmp(line, "TRACE", 5) == 0) {
      context = MakeReceiverContext(ParseLimits(line));
      continue;
    }
    Row row{};
    assert(ParseRow(line, row));
    ActionList actions{};
    assert(StepReceiver(context, row.event, actions) == FotaStatus::kOk);
    if (!SameContext(context, row.expected) ||
        !fota_test::SameActions(actions, row.actions)) {
      fprintf(stderr, "divergence at trace line %lu\n", number);
      assert(false);
    }
    ++steps;
  }
  fclose(file);
  assert(steps > 4000UL);
}

void DefaultLimitsComeFromConfig() {
  const ReceiverLimits limits = DefaultReceiverLimits();
  assert(limits.receive == config::kReceiverReceiveRetries);
  assert(limits.sync == config::kReceiverSyncRetries);
  assert(limits.write_time == config::kReceiverWriteTimeMs);
  assert(limits.sync_time == config::kReceiverSyncTimeMs);
  assert(limits.checkpoint_time == config::kReceiverCheckpointTimeMs);
  assert(limits.negotiation_time == config::kReceiverNegotiationTimeMs);
  assert(limits.launch_tolerance == config::kReceiverLaunchToleranceMs);
}

void TicketExhaustionStopsSafely() {
  ReceiverContext context = MakeReceiverContext(DefaultReceiverLimits());
  context.ticket = kNoTicket - 1U;
  ReceiverEvent event{};
  event.kind = ReceiverEventKind::kStart;
  event.has_session = true;
  event.session = 1U;
  event.size = 512U;
  event.ok = true;
  event.fresh = true;
  ActionList actions{};
  assert(StepReceiver(context, event, actions) == FotaStatus::kOk);
  assert(context.state == ReceiverState::kStopped);
  assert(actions.count == 0U);
}
}  // namespace

int main() {
  DefaultLimitsComeFromConfig();
  ReplayReferenceTrace();
  TicketExhaustionStopsSafely();
  return 0;
}
