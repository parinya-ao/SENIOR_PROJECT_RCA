#include <assert.h>
#include <stdio.h>
#include <string.h>

#include "receiver/bootloader/fota_boot.h"
#include "trace_names.h"

namespace {
using namespace fota;
using fota_test::Tokens;

constexpr const char* kStates[] = {"check",   "install",   "recovery",
                                   "run_app", "wait_updi", "stopped"};
constexpr const char* kImages[] = {"none", "active", "target", "golden"};
constexpr const char* kKinds[] = {"init", "reset", "op_done", "handoff_ready"};

struct Row {
  BootEvent event;
  BootContext expected;
  ActionList actions;
};

void ParseEvent(char* text, BootEvent& e) {
  Tokens in(text);
  e.kind = static_cast<BootEventKind>(fota_test::IndexOf(kKinds, in.Word()));
  e.ticket = fota_test::TicketFromSigned(in.Signed());
  e.ok = in.Flag();
  e.image = static_cast<BootImage>(fota_test::IndexOf(kImages, in.Word()));
  e.start = in.Unsigned();
  e.size = in.Unsigned();
  e.retryable = in.Flag();
  e.claimed = in.Flag();
}

void ParseContext(char* text, BootContext& c) {
  Tokens in(text);
  c.state = static_cast<BootState>(fota_test::IndexOf(kStates, in.Word()));
  c.image = static_cast<BootImage>(fota_test::IndexOf(kImages, in.Word()));
  c.start = in.Unsigned();
  c.pages = in.Unsigned();
  c.page = in.Unsigned();
  c.retries_left = in.Unsigned();
  c.operation = fota_test::ParseAction(in.Word());
  c.ticket = in.Unsigned();
  c.claimed = in.Flag();
  c.verified = in.Flag();
}

bool SameContext(const BootContext& a, const BootContext& b) {
  return a.state == b.state && a.image == b.image && a.start == b.start &&
         a.pages == b.pages && a.page == b.page &&
         a.retries_left == b.retries_left && a.operation == b.operation &&
         a.ticket == b.ticket && a.claimed == b.claimed &&
         a.verified == b.verified;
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

void ReplayReferenceTrace() {
  FILE* file = fopen("tests/fota/vectors/boot_trace.txt", "r");
  assert(file != nullptr);
  char line[512];
  BootContext context = MakeBootContext();
  unsigned long steps = 0UL;
  unsigned long number = 0UL;
  bool recovery_changed = false;
  while (fgets(line, sizeof line, file) != nullptr) {
    ++number;
    char* terminator = strpbrk(line, "\r\n");
    if (terminator != nullptr) {
      *terminator = '\0';
    }
    if (strncmp(line, "TRACE", 5) == 0) {
      context = MakeBootContext();
      recovery_changed = false;
      continue;
    }
    Row row{};
    assert(ParseRow(line, row));
    if (recovery_changed) {
      if (row.event.kind != BootEventKind::kReset) continue;
      context.ticket = row.expected.ticket - 1U;
      recovery_changed = false;
    }
    // The reference traces were recorded with a 16 KiB BOOT region.
    if (row.event.start >= 0x4000U) row.event.start += 0x2000U;
    if (row.event.size >= 0x1C000U) row.event.size -= 0x2000U;
    if (row.expected.start >= 0x4000U) row.expected.start += 0x2000U;
    if (row.expected.pages == 224U) row.expected.pages = 208U;
    for (uint8_t index = 0U; index < row.actions.count; ++index) {
      Action& action = row.actions.items[index];
      if (action.kind == ActionKind::kFlashErase ||
          action.kind == ActionKind::kFlashWrite ||
          action.kind == ActionKind::kFlashReadback ||
          action.kind == ActionKind::kJumpApp) {
        action.arg0 += 0x2000U;
      }
    }
    ActionList actions{};
    const bool new_recovery =
        row.event.kind == BootEventKind::kOpDone &&
        row.event.ticket == context.ticket && !row.event.ok &&
        context.state == BootState::kCheck &&
        (context.operation == ActionKind::kAuthenticateStaged ||
         (context.operation == ActionKind::kAuthenticateFlash &&
          context.image == BootImage::kTarget && context.claimed));
    assert(StepBoot(context, row.event, actions) == FotaStatus::kOk);
    if (new_recovery) {
      // Follow the new paths independently in RecoveryChecksActiveBeforeGolden
      // and the runner tests.
      recovery_changed = true;
      continue;
    }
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

void RecoveryChecksActiveBeforeGolden() {
  BootContext context = MakeBootContext();
  ActionList actions{};
  BootEvent event{};
  event.kind = BootEventKind::kReset;
  assert(StepBoot(context, event, actions) == FotaStatus::kOk);
  const auto reply = [&](bool ok, BootImage image, bool claimed = false) {
    BootEvent done{BootEventKind::kOpDone,
                   context.ticket,
                   ok,
                   image,
                   0x6000U,
                   513U,
                   false,
                   claimed};
    assert(StepBoot(context, done, actions) == FotaStatus::kOk &&
           actions.count == 1U);
    return actions.items[0].kind;
  };
  assert(reply(true, BootImage::kTarget, true) ==
         ActionKind::kAuthenticateFlash);
  assert(reply(false, BootImage::kTarget) == ActionKind::kAuthenticateStaged);
  assert(reply(false, BootImage::kTarget) == ActionKind::kCheckActiveFlash);
  assert(reply(true, BootImage::kActive) == ActionKind::kFinalizeWrite);
  assert(context.image == BootImage::kActive);
}

void NeverWritesOutsideApplicationRange() {
  BootContext context = MakeBootContext();
  ActionList actions{};
  BootEvent event{};
  event.kind = BootEventKind::kReset;
  assert(StepBoot(context, event, actions) == FotaStatus::kOk);
  assert(actions.items[0].kind == ActionKind::kInspectMetadata);
  event = BootEvent{};
  event.kind = BootEventKind::kOpDone;
  event.ticket = context.ticket;
  event.ok = true;
  event.image = BootImage::kTarget;
  event.start = 0U;
  event.size = 512U;
  assert(StepBoot(context, event, actions) == FotaStatus::kOk);
  assert(context.state == BootState::kRecovery);
  assert(actions.items[0].kind == ActionKind::kAuthenticateGolden);
}

void TicketExhaustionHoldsForUpdi() {
  BootContext context = MakeBootContext();
  context.ticket = kNoTicket - 1U;
  BootEvent event{};
  event.kind = BootEventKind::kReset;
  ActionList actions{};
  assert(StepBoot(context, event, actions) == FotaStatus::kOk);
  assert(context.state == BootState::kWaitUpdi);
  assert(actions.count == 1U && actions.items[0].kind == ActionKind::kHoldUpdi);
}
}  // namespace

int main() {
  ReplayReferenceTrace();
  RecoveryChecksActiveBeforeGolden();
  NeverWritesOutsideApplicationRange();
  TicketExhaustionHoldsForUpdi();
  return 0;
}
