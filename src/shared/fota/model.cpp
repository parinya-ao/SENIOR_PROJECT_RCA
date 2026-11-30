#include "shared/fota/model.h"

namespace fota {

bool Transferable(uint32_t size) {
  return (size > 0U) && (size <= kMaxFirmwareBytes);
}

uint32_t PageCount(uint32_t size) {
  const uint32_t whole = size / config::kPageSizeBytes;
  return whole + (((size % config::kPageSizeBytes) != 0U) ? 1U : 0U);
}

FotaStatus PageAddress(uint32_t start, uint32_t pages, uint32_t page,
                       uint32_t& address) {
  const bool start_ok = (start >= config::kAppStart) &&
                        (start < config::kAppEnd) &&
                        ((start % config::kPageSizeBytes) == 0U);
  if (!start_ok) {
    return FotaStatus::kUnsafeMemoryRange;
  }
  const uint32_t capacity = (config::kAppEnd - start) / config::kPageSizeBytes;
  if ((pages == 0U) || (pages > capacity) || (page >= pages)) {
    return FotaStatus::kUnsafeMemoryRange;
  }
  address = start + (page * config::kPageSizeBytes);
  return FotaStatus::kOk;
}

bool AdvanceTicket(uint32_t& ticket) {
  if (ticket >= (kNoTicket - 1U)) {
    return false;
  }
  ++ticket;
  return true;
}

bool TimeAtOrAfter(uint32_t now, uint32_t deadline) {
  return static_cast<int32_t>(now - deadline) >= 0;
}

bool TimeBefore(uint32_t now, uint32_t deadline) {
  return !TimeAtOrAfter(now, deadline);
}

bool TimeAfter(uint32_t now, uint32_t deadline) {
  return static_cast<int32_t>(now - deadline) > 0;
}

}  // namespace fota
