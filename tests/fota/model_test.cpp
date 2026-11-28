#include "shared/fota/model.h"

#include <assert.h>

namespace {
using fota::FotaStatus;
using namespace fota::config;

void PageCountBoundaries() {
  assert(fota::PageCount(1U) == 1U);
  assert(fota::PageCount(kPageSizeBytes) == 1U);
  assert(fota::PageCount(kPageSizeBytes + 1U) == 2U);
  assert(fota::PageCount(0x1A000U) == 208U);
  assert(fota::PageCount(0xFFFFFFFFU) == 8388608U);
}

void TransferableBoundaries() {
  assert(!fota::Transferable(0U));
  assert(fota::Transferable(1U));
  assert(fota::Transferable(0x1A000U));
  assert(!fota::Transferable(0x1A001U));
}

void PageAddressRules() {
  uint32_t address = 0U;
  assert(fota::PageAddress(0x6000U, 208U, 0U, address) == FotaStatus::kOk);
  assert(address == 0x6000U);
  assert(fota::PageAddress(0x6000U, 208U, 207U, address) == FotaStatus::kOk);
  assert(address == 0x1FE00U);
  assert(fota::PageAddress(0x6000U, 208U, 208U, address) ==
         FotaStatus::kUnsafeMemoryRange);
  assert(fota::PageAddress(0x6000U, 209U, 0U, address) ==
         FotaStatus::kUnsafeMemoryRange);
  assert(fota::PageAddress(0x6000U, 0U, 0U, address) ==
         FotaStatus::kUnsafeMemoryRange);
  assert(fota::PageAddress(0x6001U, 10U, 0U, address) ==
         FotaStatus::kUnsafeMemoryRange);
  assert(fota::PageAddress(0x5E00U, 10U, 0U, address) ==
         FotaStatus::kUnsafeMemoryRange);
  assert(fota::PageAddress(0x20000U, 1U, 0U, address) ==
         FotaStatus::kUnsafeMemoryRange);
  assert(fota::PageAddress(0x1FE00U, 1U, 0U, address) == FotaStatus::kOk);
  assert(fota::PageAddress(0x1FE00U, 2U, 0U, address) ==
         FotaStatus::kUnsafeMemoryRange);
}

void WindowMasks() {
  assert(fota::kFullMask == 15U);
  assert(fota::kWindowMask == 1U);
  assert(fota::kWindowsPerPage == 4U);
}

void TicketRefusesWrap() {
  uint32_t ticket = 0U;
  assert(fota::AdvanceTicket(ticket) && ticket == 1U);
  ticket = fota::kNoTicket - 2U;
  assert(fota::AdvanceTicket(ticket) && ticket == fota::kNoTicket - 1U);
  assert(!fota::AdvanceTicket(ticket) && ticket == fota::kNoTicket - 1U);
}

void TimeComparisonSurvivesWrap() {
  assert(fota::TimeAtOrAfter(10U, 10U));
  assert(!fota::TimeAtOrAfter(9U, 10U));
  assert(fota::TimeAtOrAfter(5U, 0xFFFFFFF0U));
  assert(!fota::TimeAtOrAfter(0xFFFFFFF0U, 5U));
  assert(fota::TimeBefore(0xFFFFFFF0U, 5U));
  assert(!fota::TimeBefore(5U, 5U));
  assert(fota::TimeAfter(6U, 5U));
  assert(!fota::TimeAfter(5U, 5U));
  assert(fota::TimeAfter(3U, 0xFFFFFFF0U));
}

void ActionListIsBounded() {
  fota::ActionList list{};
  for (uint8_t index = 0U; index < fota::kMaxActions; ++index) {
    assert(list.Push(fota::ActionKind::kSendStart, index, 0U, 7U));
  }
  assert(!list.Push(fota::ActionKind::kSendStart, 9U, 0U, 7U));
  assert(list.count == fota::kMaxActions);
  assert(list.items[2].arg0 == 2U && list.items[2].ticket == 7U);
  list.Clear();
  assert(list.count == 0U);
}

void RetryLimitsFitUint8() { assert(fota::kMaxRetryLimit == 255U); }
}  // namespace

int main() {
  PageCountBoundaries();
  TransferableBoundaries();
  PageAddressRules();
  WindowMasks();
  TicketRefusesWrap();
  TimeComparisonSurvivesWrap();
  ActionListIsBounded();
  RetryLimitsFitUint8();
  return 0;
}
