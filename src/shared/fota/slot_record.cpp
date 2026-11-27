#include "shared/fota/slot_record.h"

#include <string.h>

#include "byte_codec.h"

namespace fota {
namespace {

constexpr uint8_t kJournalVersion = 1U;
constexpr uint8_t kKindMask = 3U;
constexpr uint8_t kClaimedFlag = 1U << 5U;
constexpr uint8_t kFlagLimit = 1U << 6U;
constexpr uint8_t kReasonGolden = 2U;
constexpr size_t kHeaderCount = 3U;

bool AllZero(const uint8_t* bytes, size_t length) {
  uint8_t accumulated = 0U;
  for (size_t index = 0U; index < length; ++index) {
    accumulated = static_cast<uint8_t>(accumulated | bytes[index]);
  }
  return accumulated == 0U;
}

bool SameImage(const HeaderImage& a, const HeaderImage& b) {
  return (a.present == b.present) && (!a.present || (memcmp(a.bytes, b.bytes, config::kHeaderSize) == 0));
}

bool Decode(const HeaderImage& image, HeaderPacket& packet) {
  return image.present && (DecodeHeader(image.bytes, config::kHeaderSize, packet) == FotaStatus::kOk) &&
         Transferable(packet.firmware_size);
}

bool HeadersValid(const Slot& slot) {
  const HeaderImage* images[kHeaderCount] = {&slot.candidate, &slot.active, &slot.outcome};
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
  const bool reason_ok = (slot.reason == 0U) || (slot.reason == kReasonGolden);
  return reason_ok && (slot.report == (slot.reason == 0U)) && (outcome.session_id <= slot.consumed);
}

bool StagedValid(const Slot& slot) {
  HeaderPacket candidate{};
  if (!Decode(slot.candidate, candidate)) {
    return false;
  }
  const uint32_t count = PageCount(candidate.firmware_size);
  if ((slot.extent != (count * config::kPageSizeBytes)) || (slot.pages_done == 0U) || (slot.pages_done > count)) {
    return false;
  }
  if (slot.kind == SlotKind::kInstall) {
    return (slot.pages_done == count) && (candidate.session_id == slot.consumed);
  }
  return !slot.claimed && (candidate.session_id > slot.consumed) &&
         ((slot.kind == SlotKind::kCheckpoint) || (slot.pages_done == count));
}

}  // namespace

bool SlotValid(const Slot& slot) {
  if (!HeadersValid(slot) || !OutcomeValid(slot)) {
    return false;
  }
  if (slot.kind == SlotKind::kActive) {
    return !slot.claimed && !slot.candidate.present && slot.active.present && (slot.pages_done == 0U) &&
           (slot.extent == 0U) && (slot.staged_crc == 0U);
  }
  return slot.candidate.present && StagedValid(slot);
}

FotaStatus EncodeSlot(const Slot& slot, uint32_t device, uint8_t key_version, uint8_t* payload) {
  if ((payload == nullptr) || (slot.pages_done > UINT16_MAX)) {
    return FotaStatus::kInvalidArgument;
  }
  const HeaderImage* images[kHeaderCount] = {&slot.candidate, &slot.active, &slot.outcome};
  uint8_t flags = static_cast<uint8_t>(slot.kind);
  for (size_t index = 0U; index < kHeaderCount; ++index) {
    flags = static_cast<uint8_t>(flags | (images[index]->present ? (1U << (index + 2U)) : 0U));
  }
  if (slot.claimed) {
    flags = static_cast<uint8_t>(flags | kClaimedFlag);
  }
  memset(payload, 0, kSlotPayloadBytes);
  payload[0] = flags;
  iw::core::StoreLittleEndian32(&payload[1], slot.consumed);
  iw::core::StoreLittleEndian16(&payload[5], static_cast<uint16_t>(slot.pages_done));
  iw::core::StoreLittleEndian32(&payload[7], slot.extent);
  iw::core::StoreLittleEndian32(&payload[11], slot.staged_crc);
  iw::core::StoreLittleEndian32(&payload[15], device);
  payload[19] = key_version;
  payload[20] = slot.reason;
  for (size_t index = 0U; index < kHeaderCount; ++index) {
    if (images[index]->present) {
      memcpy(&payload[kSlotFieldBytes + (index * config::kHeaderSize)], images[index]->bytes, config::kHeaderSize);
    }
  }
  return FotaStatus::kOk;
}

FotaStatus DecodeSlot(const uint8_t* payload, uint32_t device, uint8_t key_version, Slot& slot) {
  if (payload == nullptr) {
    return FotaStatus::kInvalidArgument;
  }
  const uint8_t flags = payload[0];
  if ((flags >= kFlagLimit) || (iw::core::LoadLittleEndian32(&payload[15]) != device) ||
      (payload[19] != key_version)) {
    return FotaStatus::kStorageFailure;
  }
  Slot decoded{};
  HeaderImage* images[kHeaderCount] = {&decoded.candidate, &decoded.active, &decoded.outcome};
  for (size_t index = 0U; index < kHeaderCount; ++index) {
    const uint8_t* source = &payload[kSlotFieldBytes + (index * config::kHeaderSize)];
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
  decoded.report = decoded.outcome.present && (decoded.reason == 0U);
  if (!SlotValid(decoded)) {
    return FotaStatus::kStorageFailure;
  }
  slot = decoded;
  return FotaStatus::kOk;
}

FotaStatus SlotStore::Open(uint32_t device, uint8_t key_version) {
  device_ = device;
  key_version_ = key_version;
  return journal_.Configure(kSlotPayloadBytes, kJournalVersion);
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
    return FotaStatus::kOk;
  }
  const FotaStatus decoded = DecodeSlot(entries[count - 1U].payload, device_, key_version_, slot);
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
  if (!SlotValid(slot) || (EncodeSlot(slot, device_, key_version_, payload) != FotaStatus::kOk)) {
    return FotaStatus::kInvalidArgument;
  }
  uint8_t existing[kSlotPayloadBytes];
  if (present && (EncodeSlot(current, device_, key_version_, existing) == FotaStatus::kOk) &&
      (memcmp(existing, payload, kSlotPayloadBytes) == 0)) {
    return FotaStatus::kOk;
  }
  if (journal_.Save(payload) != FotaStatus::kOk) {
    return FotaStatus::kStorageFailure;
  }
  Slot stored{};
  uint8_t stored_payload[kSlotPayloadBytes];
  const bool readable = (Load(stored, present) == FotaStatus::kOk) && present &&
                        (EncodeSlot(stored, device_, key_version_, stored_payload) == FotaStatus::kOk);
  return (readable && (memcmp(stored_payload, payload, kSlotPayloadBytes) == 0)) ? FotaStatus::kOk
                                                                                  : FotaStatus::kStorageFailure;
}

FotaStatus SlotStore::SaveProgress(SlotKind kind, const HeaderImage& candidate, uint32_t pages_done,
                                   uint32_t staged_crc, const HeaderImage* factory) {
  HeaderPacket header{};
  Slot prior{};
  bool present = false;
  if (!Decode(candidate, header)) {
    return FotaStatus::kInvalidArgument;
  }
  if (Load(prior, present) != FotaStatus::kOk) {
    return FotaStatus::kStorageFailure;
  }
  Slot next{};
  next.consumed = present ? prior.consumed : 0U;
  if (kind == SlotKind::kInstall) {
    const bool admissible = present && ((prior.kind == SlotKind::kVerified) || (prior.kind == SlotKind::kInstall)) &&
                            SameImage(prior.candidate, candidate);
    if (!admissible) {
      return FotaStatus::kInvalidState;
    }
    if (prior.kind == SlotKind::kInstall) {
      return prior.claimed ? FotaStatus::kInvalidState : FotaStatus::kOk;
    }
    next.consumed = header.session_id;
  } else if (present && (prior.kind == SlotKind::kInstall)) {
    return FotaStatus::kInvalidState;
  }
  next.kind = kind;
  next.candidate = candidate;
  next.active = present ? prior.active : ((factory != nullptr) ? *factory : HeaderImage{});
  next.outcome = present ? prior.outcome : HeaderImage{};
  next.report = present && prior.report;
  next.reason = present ? prior.reason : 0U;
  next.pages_done = pages_done;
  next.extent = PageCount(header.firmware_size) * config::kPageSizeBytes;
  next.staged_crc = staged_crc;
  return Store(next);
}

FotaStatus SlotStore::Inspect(BootChoice& choice) const {
  Slot slot{};
  bool present = false;
  choice = BootChoice{};
  if (Load(slot, present) != FotaStatus::kOk) {
    return FotaStatus::kStorageFailure;
  }
  if (!present) {
    return FotaStatus::kOk;
  }
  const bool pending = slot.kind == SlotKind::kInstall;
  const bool unresolved = pending && !SameImage(slot.outcome, slot.candidate);
  const HeaderImage& source = unresolved ? slot.candidate : slot.active;
  HeaderPacket header{};
  if (!Decode(source, header)) {
    return FotaStatus::kOk;
  }
  choice.image = unresolved ? BootImageChoice::kTarget : BootImageChoice::kActive;
  choice.header = source;
  choice.claimed = pending && slot.claimed;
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

FotaStatus SlotStore::Finalize(const HeaderImage& active, bool golden) {
  Slot slot{};
  bool present = false;
  if (!active.present || (Load(slot, present) != FotaStatus::kOk)) {
    return FotaStatus::kStorageFailure;
  }
  if (!present) {
    Slot fresh{};
    fresh.kind = SlotKind::kActive;
    fresh.active = active;
    return Store(fresh);
  }
  if ((slot.kind == SlotKind::kInstall) && !SameImage(slot.outcome, slot.candidate)) {
    if (!golden && (!slot.claimed || !SameImage(active, slot.candidate))) {
      return FotaStatus::kInvalidState;
    }
    slot.active = active;
    slot.outcome = slot.candidate;
    slot.reason = golden ? kReasonGolden : 0U;
    slot.report = !golden;
  } else {
    slot.active = active;
  }
  return Store(slot);
}

FotaStatus SlotStore::CloseIntent(bool flash_verified) {
  Slot slot{};
  bool present = false;
  if (Load(slot, present) != FotaStatus::kOk) {
    return FotaStatus::kStorageFailure;
  }
  if (!present || (slot.kind != SlotKind::kInstall) || !flash_verified) {
    return FotaStatus::kInvalidState;
  }
  slot.kind = SlotKind::kActive;
  slot.candidate = HeaderImage{};
  slot.pages_done = 0U;
  slot.extent = 0U;
  slot.staged_crc = 0U;
  slot.claimed = false;
  return Store(slot);
}

}  // namespace fota
