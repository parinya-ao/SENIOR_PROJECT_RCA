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
  while (fgets(line, sizeof line, file) != nullptr) {
    ++number;
    char* terminator = strpbrk(line, "\r\n");
    if (terminator != nullptr) {
      *terminator = '\0';
    }
    if (strncmp(line, "TRACE", 5) == 0) {
      context = MakeBootContext();
      continue;
    }
    Row row{};
    assert(ParseRow(line, row));
    ActionList actions{};
    assert(StepBoot(context, row.event, actions) == FotaStatus::kOk);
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

void ClaimedTargetChecksGoldenBeforeRecovery() {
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
  assert(reply(false, BootImage::kTarget) == ActionKind::kCheckGoldenFlash);
  assert(reply(false, BootImage::kTarget) == ActionKind::kAuthenticateGolden);
  assert(reply(true, BootImage::kGolden) == ActionKind::kFlashErase);
  assert(context.image == BootImage::kGolden);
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
  ClaimedTargetChecksGoldenBeforeRecovery();
  NeverWritesOutsideApplicationRange();
  TicketExhaustionHoldsForUpdi();
  return 0;
}
