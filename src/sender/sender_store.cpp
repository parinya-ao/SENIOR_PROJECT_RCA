#include "sender/sender_store.h"

#include <string.h>

#include "byte_codec.h"
#include "shared/fota/packet.h"

using core::LoadLittleEndian32;
using core::StoreLittleEndian32;

namespace fota {
namespace {

constexpr uint8_t kJournalVersion = 1U;
constexpr uint8_t kFlagsCounter = 0U;
constexpr uint8_t kFlagsPending = 1U;
constexpr uint8_t kFlagsResult = 2U;
constexpr size_t kFlagsOffset = 4U;
constexpr size_t kHeaderOffset = 5U;
constexpr size_t kPendingOffset = kHeaderOffset + config::kHeaderSize;
constexpr size_t kResultOffset = kPendingOffset + kInstallSize;

bool AllZero(const uint8_t* bytes, size_t length) {
  uint8_t accumulated = 0U;
  for (size_t index = 0U; index < length; ++index) {
    accumulated = static_cast<uint8_t>(accumulated | bytes[index]);
  }
  return accumulated == 0U;
}

void Pack(const SenderSnapshot& s, uint8_t* payload) {
  memset(payload, 0, kSenderPayloadBytes);
  StoreLittleEndian32(payload, s.counter);
  if (s.has_pending) {
    payload[kFlagsOffset] = kFlagsPending;
  } else if (s.has_result) {
    payload[kFlagsOffset] = kFlagsResult;
  } else {
    payload[kFlagsOffset] = kFlagsCounter;
  }
  if (s.has_header) {
    memcpy(&payload[kHeaderOffset], s.header, config::kHeaderSize);
  }
  if (s.has_pending) {
    memcpy(&payload[kPendingOffset], s.pending, kInstallSize);
  }
  if (s.has_result) {
    memcpy(&payload[kResultOffset], s.result, kStatusSize);
  }
}

FotaStatus ParseCounter(const uint8_t* payload) {
  if (!AllZero(&payload[kHeaderOffset], kSenderPayloadBytes - kHeaderOffset)) {
    return FotaStatus::kStorageFailure;
  }
  return FotaStatus::kOk;
}

FotaStatus ParseTransaction(const ControlContext& control,
                            const uint8_t* payload, SenderSnapshot& s) {
  const uint8_t flags = payload[kFlagsOffset];
  HeaderPacket header{};
  if (DecodeHeader(&payload[kHeaderOffset], config::kHeaderSize, header) !=
      FotaStatus::kOk) {
    return FotaStatus::kStorageFailure;
  }
  if (header.session_id != s.counter) {
    return FotaStatus::kStorageFailure;
  }
  const uint8_t* pending = &payload[kPendingOffset];
  const uint8_t* result = &payload[kResultOffset];
  StatusReport report{};
  bool valid = false;
  if (flags == kFlagsPending) {
    valid = AllZero(result, kStatusSize) &&
            (VerifyInstallRequest(control, header, pending, kInstallSize) ==
             FotaStatus::kOk);
  } else {
    valid = AllZero(pending, kInstallSize) &&
            (VerifyStatus(control, header, result, kStatusSize, report) ==
             FotaStatus::kOk) &&
            (report.phase == StatusPhase::kInstall);
  }
  if (!valid) {
    return FotaStatus::kStorageFailure;
  }
  s.has_header = true;
  memcpy(s.header, &payload[kHeaderOffset], config::kHeaderSize);
  s.has_pending = flags == kFlagsPending;
  s.has_result = flags == kFlagsResult;
  if (s.has_pending) {
    memcpy(s.pending, pending, kInstallSize);
  } else {
    memcpy(s.result, result, kStatusSize);
  }
  return FotaStatus::kOk;
}

FotaStatus Parse(const ControlContext& control, const uint8_t* payload,
                 SenderSnapshot& s) {
  s = SenderSnapshot{};
  s.counter = LoadLittleEndian32(payload);
  const uint8_t flags = payload[kFlagsOffset];
  if (flags == kFlagsCounter) {
    return ParseCounter(payload);
  }
  if ((flags == kFlagsPending) || (flags == kFlagsResult)) {
    return ParseTransaction(control, payload, s);
  }
  return FotaStatus::kStorageFailure;
}

bool SameHeader(const SenderSnapshot& a, const SenderSnapshot& b) {
  return (a.has_header == b.has_header) &&
         (memcmp(a.header, b.header, config::kHeaderSize) == 0);
}

bool SameSnapshot(const SenderSnapshot& a, const SenderSnapshot& b) {
  return (a.counter == b.counter) && SameHeader(a, b) &&
         (a.has_pending == b.has_pending) && (a.has_result == b.has_result) &&
         (memcmp(a.pending, b.pending, kInstallSize) == 0) &&
         (memcmp(a.result, b.result, kStatusSize) == 0);
}

bool ValidSequence(const SenderSnapshot& older, const SenderSnapshot& newer) {
  if (older.counter > newer.counter) {
    return false;
  }
  if (older.has_pending && (!newer.has_result || !SameHeader(older, newer))) {
    return false;
  }
  return !((older.counter == newer.counter) &&
           !(older.has_pending || newer.has_pending));
}

bool Admissible(const SenderSnapshot& prior, const SenderSnapshot& next) {
  if (next.has_pending && next.has_result) {
    return false;
  }
  if (!next.has_pending && !next.has_result) {
    return !prior.has_pending && (next.counter > prior.counter);
  }
  if (!next.has_header || (next.counter != prior.counter)) {
    return false;
  }
  if (next.has_pending) {
    return !prior.has_pending && !prior.has_result;
  }
  return prior.has_pending && SameHeader(prior, next);
}

}  // namespace

FotaStatus SenderStore::Open(const ControlContext& control) {
  control_ = control;
  return journal_.Configure(kSenderPayloadBytes, kJournalVersion);
}

FotaStatus SenderStore::Load(SenderSnapshot& snapshot) const {
  JournalEntry entries[2];
  uint8_t count = 0U;
  const FotaStatus read = journal_.Read(entries, count);
  if (read != FotaStatus::kOk) {
    return read;
  }
  SenderSnapshot parsed[2] = {};
  for (uint8_t index = 0U; index < count; ++index) {
    if (Parse(control_, entries[index].payload, parsed[index]) !=
        FotaStatus::kOk) {
      return FotaStatus::kStorageFailure;
    }
  }
  if ((count == 2U) && !ValidSequence(parsed[0], parsed[1])) {
    return FotaStatus::kStorageFailure;
  }
  snapshot = (count == 0U) ? SenderSnapshot{} : parsed[count - 1U];
  return FotaStatus::kOk;
}

FotaStatus SenderStore::Save(const SenderSnapshot& snapshot) {
  SenderSnapshot prior{};
  if (Load(prior) != FotaStatus::kOk) {
    return FotaStatus::kStorageFailure;
  }
  if (!Admissible(prior, snapshot)) {
    return FotaStatus::kInvalidState;
  }
  uint8_t payload[kSenderPayloadBytes];
  SenderSnapshot checked{};
  Pack(snapshot, payload);
  if (Parse(control_, payload, checked) != FotaStatus::kOk) {
    return FotaStatus::kInvalidArgument;
  }
  if (journal_.Save(payload) != FotaStatus::kOk) {
    return FotaStatus::kStorageFailure;
  }
  SenderSnapshot stored{};
  if ((Load(stored) != FotaStatus::kOk) || !SameSnapshot(stored, snapshot)) {
    return FotaStatus::kStorageFailure;
  }
  return FotaStatus::kOk;
}

}  // namespace fota
