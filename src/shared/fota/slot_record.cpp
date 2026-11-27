#include "shared/fota/slot_record.h"

#include <string.h>

#include "byte_codec.h"

namespace fota {
namespace {

constexpr uint8_t kJournalVersion = 2U;
constexpr uint8_t kKindMask = 3U;
constexpr uint8_t kClaimedFlag = 1U << 5U;
constexpr uint8_t kGoldenFlag = 1U << 6U;
constexpr uint8_t kFlagLimit = 1U << 7U;
constexpr uint8_t kReasonInstallFailed = 2U;
constexpr size_t kHeaderCount = 3U;

bool AllZero(const uint8_t* bytes, size_t length) {
  uint8_t accumulated = 0U;
  for (size_t index = 0U; index < length; ++index) {
    accumulated = static_cast<uint8_t>(accumulated | bytes[index]);
  }
  return accumulated == 0U;
}

bool SameImage(const HeaderImage& a, const HeaderImage& b) {
  return (a.present == b.present) &&
         (!a.present || (memcmp(a.bytes, b.bytes, config::kHeaderSize) == 0));
}

bool Decode(const HeaderImage& image, HeaderPacket& packet) {
  return image.present &&
         (DecodeHeader(image.bytes, config::kHeaderSize, packet) ==
          FotaStatus::kOk) &&
         Transferable(packet.firmware_size);
}

bool HeadersValid(const Slot& slot) {
  const HeaderImage* images[kHeaderCount] = {&slot.candidate, &slot.active,
                                             &slot.outcome};
  for (const HeaderImage* image : images) {
    HeaderPacket packet{};
    if (image->present && !Decode(*image, packet)) {
      return false;
    }
  }
  return true;
}

bool OutcomeValid(const Slot& slot) {
  if (!slot.outcome.present) {
    return (slot.reason == 0U) && !slot.report;
  }
  HeaderPacket outcome{};
  if (!slot.active.present || !Decode(slot.outcome, outcome)) {
    return false;
  }
  const bool reason_ok =
      (slot.reason == 0U) || (slot.reason == kReasonInstallFailed);
  return reason_ok && (slot.report == (slot.reason == 0U)) &&
         (outcome.session_id <= slot.consumed);
}

bool StagedValid(const Slot& slot) {
  HeaderPacket candidate{};
  if (!Decode(slot.candidate, candidate) ||
      (candidate.firmware_version <= slot.high_water &&
       !(slot.kind == SlotKind::kInstall &&
         SameImage(slot.outcome, slot.candidate)))) {
    return false;
  }
  const uint32_t count = PageCount(candidate.firmware_size);
  if ((slot.extent != (count * config::kPageSizeBytes)) ||
      (slot.pages_done == 0U) || (slot.pages_done > count)) {
    return false;
  }
  if (slot.kind == SlotKind::kInstall) {
    return (slot.pages_done == count) &&
           (candidate.session_id == slot.consumed);
  }
  return !slot.claimed && (candidate.session_id > slot.consumed) &&
         ((slot.kind == SlotKind::kCheckpoint) || (slot.pages_done == count));
}

bool ActiveFloorValid(const Slot& slot) {
  if (!slot.active.present) return !slot.active_golden && slot.high_water == 0U;
  HeaderPacket active{};
  return Decode(slot.active, active) &&
         (slot.active_golden || active.firmware_version == slot.high_water);
}

bool NewCheckpoint(const Slot& prior, const HeaderPacket& header,
                   const HeaderImage& candidate) {
  if (prior.kind == SlotKind::kInstall) return false;
  HeaderPacket saved{};
  return !Decode(prior.candidate, saved) ||
         header.session_id > saved.session_id ||
         SameImage(prior.candidate, candidate);
}

void RetireIntent(Slot& slot) {
  slot.kind = SlotKind::kActive;
  slot.candidate = {};
  slot.pages_done = slot.extent = slot.staged_crc = 0U;
  slot.claimed = false;
}

bool ResolveIntent(Slot& slot, const HeaderImage& active, uint32_t version,
                   bool golden, bool failed) {
  if (failed && !golden && !SameImage(active, slot.active)) return false;
  const bool success = !golden && !failed;
  if (success && (!slot.claimed || !SameImage(active, slot.candidate) ||
                  version <= slot.high_water)) {
    return false;
  }
  slot.outcome = slot.candidate;
  slot.reason = success ? 0U : kReasonInstallFailed;
  slot.report = success;
  if (success) slot.high_water = version;
  return true;
}

}  // namespace

bool SlotValid(const Slot& slot) {
  if (!HeadersValid(slot) || !OutcomeValid(slot) || !ActiveFloorValid(slot)) {
    return false;
  }
  if (slot.kind == SlotKind::kActive) {
    return !slot.claimed && !slot.candidate.present && slot.active.present &&
           (slot.pages_done == 0U) && (slot.extent == 0U) &&
           (slot.staged_crc == 0U);
  }
  return slot.candidate.present && StagedValid(slot);
}

FotaStatus EncodeSlot(const Slot& slot, uint32_t device, uint8_t key_version,
                      uint8_t* payload) {
  if ((payload == nullptr) || (slot.pages_done > UINT16_MAX)) {
    return FotaStatus::kInvalidArgument;
  }
  const HeaderImage* images[kHeaderCount] = {&slot.candidate, &slot.active,
                                             &slot.outcome};
  uint8_t flags = static_cast<uint8_t>(slot.kind);
  for (size_t index = 0U; index < kHeaderCount; ++index) {
    flags = static_cast<uint8_t>(
        flags | (images[index]->present ? (1U << (index + 2U)) : 0U));
  }
  if (slot.claimed) {
    flags = static_cast<uint8_t>(flags | kClaimedFlag);
  }
  if (slot.active_golden) flags = static_cast<uint8_t>(flags | kGoldenFlag);
  memset(payload, 0, kSlotPayloadBytes);
  payload[0] = flags;
  iw::core::StoreLittleEndian32(&payload[1], slot.consumed);
  iw::core::StoreLittleEndian16(&payload[5],
                                static_cast<uint16_t>(slot.pages_done));
  iw::core::StoreLittleEndian32(&payload[7], slot.extent);
  iw::core::StoreLittleEndian32(&payload[11], slot.staged_crc);
  iw::core::StoreLittleEndian32(&payload[15], device);
  payload[19] = key_version;
  payload[20] = slot.reason;
  iw::core::StoreLittleEndian32(&payload[kLegacySlotPayloadBytes],
                                slot.high_water);
  for (size_t index = 0U; index < kHeaderCount; ++index) {
    if (images[index]->present) {
      memcpy(&payload[kSlotFieldBytes + (index * config::kHeaderSize)],
             images[index]->bytes, config::kHeaderSize);
    }
  }
  return FotaStatus::kOk;
}

static FotaStatus DecodeRecord(const uint8_t* payload, uint32_t device,
                               uint8_t key_version, Slot& slot, bool legacy) {
  if (payload == nullptr) {
    return FotaStatus::kInvalidArgument;
  }
  const uint8_t flags = payload[0];
  if ((flags >= (legacy ? kGoldenFlag : kFlagLimit)) ||
      (iw::core::LoadLittleEndian32(&payload[15]) != device) ||
      (payload[19] != key_version)) {
    return FotaStatus::kStorageFailure;
  }
  Slot decoded{};
  HeaderImage* images[kHeaderCount] = {&decoded.candidate, &decoded.active,
                                       &decoded.outcome};
  for (size_t index = 0U; index < kHeaderCount; ++index) {
    const uint8_t* source =
        &payload[kSlotFieldBytes + (index * config::kHeaderSize)];
    images[index]->present = (flags & (1U << (index + 2U))) != 0U;
    if (images[index]->present) {
      memcpy(images[index]->bytes, source, config::kHeaderSize);
    } else if (!AllZero(source, config::kHeaderSize)) {
      return FotaStatus::kStorageFailure;
    }
  }
  decoded.kind = static_cast<SlotKind>(flags & kKindMask);
  decoded.consumed = iw::core::LoadLittleEndian32(&payload[1]);
  decoded.pages_done = iw::core::LoadLittleEndian16(&payload[5]);
  decoded.extent = iw::core::LoadLittleEndian32(&payload[7]);
  decoded.staged_crc = iw::core::LoadLittleEndian32(&payload[11]);
  decoded.reason = payload[20];
  decoded.claimed = (flags & kClaimedFlag) != 0U;
  decoded.active_golden = (flags & kGoldenFlag) != 0U;
  decoded.report = decoded.outcome.present && (decoded.reason == 0U);
  if (legacy) {
    HeaderPacket active{};
    if (decoded.reason != 0U || !Decode(decoded.active, active) ||
        active.firmware_version == 0U) {
      return FotaStatus::kStorageFailure;
    }
    decoded.high_water = active.firmware_version;
  } else {
    decoded.high_water =
        iw::core::LoadLittleEndian32(&payload[kLegacySlotPayloadBytes]);
  }
  if (!SlotValid(decoded)) {
    return FotaStatus::kStorageFailure;
  }
  slot = decoded;
  return FotaStatus::kOk;
}

FotaStatus DecodeSlot(const uint8_t* payload, uint32_t device,
                      uint8_t key_version, Slot& slot) {
  return DecodeRecord(payload, device, key_version, slot, false);
}

FotaStatus SlotStore::Open(uint32_t device, uint8_t key_version) {
  device_ = device;
  key_version_ = key_version;
  return journal_.Configure(kSlotPayloadBytes, kJournalVersion,
                            kLegacySlotPayloadBytes);
}

FotaStatus SlotStore::Load(Slot& slot, bool& present) const {
  JournalEntry entries[2];
  uint8_t count = 0U;
  present = false;
  const FotaStatus read = journal_.Read(entries, count);
  if (read != FotaStatus::kOk) {
    return read;
  }
  if (count == 0U) {
    return journal_.IsErased() ? FotaStatus::kOk : FotaStatus::kStorageFailure;
  }
  const JournalEntry& latest = entries[count - 1U];
  const FotaStatus decoded =
      DecodeRecord(latest.payload, device_, key_version_, slot,
                   latest.version != kJournalVersion);
  present = decoded == FotaStatus::kOk;
  return decoded;
}

FotaStatus SlotStore::Store(const Slot& slot) {
  Slot current{};
  bool present = false;
  if (Load(current, present) != FotaStatus::kOk) {
    return FotaStatus::kStorageFailure;
  }
  uint8_t payload[kSlotPayloadBytes];
  if (!SlotValid(slot) ||
      (EncodeSlot(slot, device_, key_version_, payload) != FotaStatus::kOk)) {
    return FotaStatus::kInvalidArgument;
  }
  uint8_t existing[kSlotPayloadBytes];
  if (present &&
      (EncodeSlot(current, device_, key_version_, existing) ==
       FotaStatus::kOk) &&
      (memcmp(existing, payload, kSlotPayloadBytes) == 0)) {
    return FotaStatus::kOk;
  }
  if (journal_.Save(payload) != FotaStatus::kOk) {
    return FotaStatus::kStorageFailure;
  }
  Slot stored{};
  uint8_t stored_payload[kSlotPayloadBytes];
  const bool readable = (Load(stored, present) == FotaStatus::kOk) && present &&
                        (EncodeSlot(stored, device_, key_version_,
                                    stored_payload) == FotaStatus::kOk);
  return (readable && (memcmp(stored_payload, payload, kSlotPayloadBytes) == 0))
             ? FotaStatus::kOk
             : FotaStatus::kStorageFailure;
}

FotaStatus SlotStore::SaveProgress(SlotKind kind, const HeaderImage& candidate,
                                   uint32_t pages_done, uint32_t staged_crc,
                                   const HeaderImage* factory) {
  HeaderPacket header{};
  Slot prior{};
  bool present = false;
  if (!Decode(candidate, header)) {
    return FotaStatus::kInvalidArgument;
  }
  if (Load(prior, present) != FotaStatus::kOk) {
    return FotaStatus::kStorageFailure;
  }
  if (!present && factory != nullptr) {
    prior.active = *factory;
    HeaderPacket initial{};
    if (Decode(prior.active, initial))
      prior.high_water = initial.firmware_version;
  }
  if (header.firmware_version <= prior.high_water)
    return FotaStatus::kInvalidState;
  if (kind == SlotKind::kInstall) {
    if (!present || !SameImage(prior.candidate, candidate))
      return FotaStatus::kInvalidState;
    if (prior.kind == SlotKind::kInstall) {
      return prior.claimed ? FotaStatus::kInvalidState : FotaStatus::kOk;
    }
    if (prior.kind != SlotKind::kVerified) return FotaStatus::kInvalidState;
    prior.consumed = header.session_id;
  } else if (!NewCheckpoint(prior, header, candidate)) {
    return FotaStatus::kInvalidState;
  }
  prior.kind = kind;
  prior.candidate = candidate;
  prior.pages_done = pages_done;
  prior.extent = PageCount(header.firmware_size) * config::kPageSizeBytes;
  prior.staged_crc = staged_crc;
  return Store(prior);
}

FotaStatus SlotStore::Inspect(BootChoice& choice) const {
  Slot slot{};
  bool present = false;
  choice = BootChoice{};
  if (Load(slot, present) != FotaStatus::kOk) {
    return FotaStatus::kStorageFailure;
  }
  if (!present) {
    choice.empty = true;
    return FotaStatus::kOk;
  }
  const bool pending = slot.kind == SlotKind::kInstall;
  const bool unresolved = pending && !SameImage(slot.outcome, slot.candidate);
  const HeaderImage& source = unresolved ? slot.candidate : slot.active;
  HeaderPacket header{};
  if (!Decode(source, header)) {
    return FotaStatus::kOk;
  }
  choice.image =
      unresolved ? BootImageChoice::kTarget : BootImageChoice::kActive;
  choice.header = source;
  choice.claimed = pending && slot.claimed;
  choice.active_golden = !unresolved && slot.active_golden;
  return FotaStatus::kOk;
}

FotaStatus SlotStore::Claim() {
  Slot slot{};
  bool present = false;
  if (Load(slot, present) != FotaStatus::kOk) {
    return FotaStatus::kStorageFailure;
  }
  if (!present || (slot.kind != SlotKind::kInstall) || slot.claimed) {
    return FotaStatus::kInvalidState;
  }
  slot.claimed = true;
  return Store(slot);
}

FotaStatus SlotStore::Finalize(const HeaderImage& active, bool golden,
                               bool failed) {
  Slot slot{};
  bool present = false;
  HeaderPacket header{};
  if (!Decode(active, header) || (Load(slot, present) != FotaStatus::kOk)) {
    return FotaStatus::kStorageFailure;
  }
  if (!present) {
    if (failed || (!golden && header.firmware_version == 0U))
      return FotaStatus::kInvalidState;
    slot.kind = SlotKind::kActive;
    slot.active = active;
    slot.active_golden = golden;
    slot.high_water = golden ? 0U : header.firmware_version;
    return Store(slot);
  }
  const bool pending = slot.kind == SlotKind::kInstall &&
                       !SameImage(slot.outcome, slot.candidate);
  if (pending) {
    if (!ResolveIntent(slot, active, header.firmware_version, golden, failed)) {
      return FotaStatus::kInvalidState;
    }
  } else if (!golden && !SameImage(slot.active, active)) {
    return FotaStatus::kInvalidState;
  }
  slot.active = active;
  slot.active_golden = golden;
  if (slot.kind == SlotKind::kInstall) RetireIntent(slot);
  return Store(slot);
}

FotaStatus SlotStore::CloseIntent(bool flash_verified) {
  Slot slot{};
  bool present = false;
  if (Load(slot, present) != FotaStatus::kOk) {
    return FotaStatus::kStorageFailure;
  }
  if (!present || !flash_verified) {
    return FotaStatus::kInvalidState;
  }
  if (slot.kind == SlotKind::kActive && slot.outcome.present)
    return FotaStatus::kOk;
  if (slot.kind != SlotKind::kInstall ||
      !SameImage(slot.outcome, slot.candidate)) {
    return FotaStatus::kInvalidState;
  }
  RetireIntent(slot);
  return Store(slot);
}

}  // namespace fota
