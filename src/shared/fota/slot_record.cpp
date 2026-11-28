#include "shared/fota/slot_record.h"

#include <string.h>

#include "avr128da28_device.h"
#include "avr128da28_eeprom.h"
#include "byte_codec.h"
#include "shared/fota/packet.h"

namespace fota {
namespace {

constexpr uint8_t kJournalVersion = config::kEepromFormatVersion;
constexpr uint8_t kKindMask = 3U;
constexpr uint8_t kClaimedFlag = 1U << 5U;
constexpr uint8_t kFlagLimit = 1U << 6U;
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
      (slot.reason == 0U) || (slot.reason == config::kReasonInstallFailed);
  return reason_ok && (slot.report == (slot.reason == 0U)) &&
         (outcome.session_id <= slot.consumed);
}

bool StagedValid(const Slot& slot) {
  HeaderPacket candidate{};
  if (!Decode(slot.candidate, candidate)) {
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

bool LayoutValid(const Slot& slot) {
  const RawLayout& layout = slot.raw_layout;
  HeaderPacket golden{};
  return layout.data_start == config::kStorageRawLba &&
         layout.golden == config::kStorageGoldenLba &&
         (layout.staged == 0U || layout.staged == layout.data_start) &&
         (slot.kind != SlotKind::kInstall || layout.staged != 0U) &&
         (layout.staged == 0U || slot.candidate.present ||
          slot.outcome.present) &&
         Decode(layout.golden_header, golden) &&
         slot.active_golden == SameImage(slot.active, layout.golden_header);
}

bool Follows(const Slot& prior, const Slot& next) {
  if (next.consumed < prior.consumed) return false;
  if (prior.kind == SlotKind::kInstall) {
    if (next.kind != SlotKind::kInstall)
      return next.kind == SlotKind::kActive &&
             SameImage(next.outcome, prior.candidate);
    return SameImage(prior.candidate, next.candidate) &&
           prior.raw_layout.staged == next.raw_layout.staged &&
           prior.raw_layout.golden == next.raw_layout.golden &&
           prior.raw_layout.data_start == next.raw_layout.data_start &&
           SameImage(prior.raw_layout.golden_header,
                     next.raw_layout.golden_header) &&
           (!prior.claimed || next.claimed);
  }
  return next.kind != SlotKind::kInstall ||
         (prior.kind == SlotKind::kVerified &&
          SameImage(prior.candidate, next.candidate) &&
          next.consumed > prior.consumed && !next.claimed);
}

bool LegacyRecordPresent() {
  for (uint16_t base = 0U; base < kJournalEepromBytes;
       base += kJournalSlotBytes) {
    uint8_t version = 0U;
    uint8_t marker = 0U;
    if (iw::avr128da28::ReadEeprom(base, &version, 1U) !=
            iw::avr128da28::PlatformResult::kOk ||
        iw::avr128da28::ReadEeprom(
            static_cast<uint16_t>(base + kJournalHeaderBytes +
                                  kSlotHeaderPayloadBytes + 2U),
            &marker, 1U) != iw::avr128da28::PlatformResult::kOk ||
        (version != kJournalVersion && marker == kJournalCommitted))
      return true;
  }
  return false;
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

bool ResolveIntent(Slot& slot, const HeaderImage& active, bool golden,
                   bool failed) {
  if (failed && !golden && !SameImage(active, slot.active)) return false;
  const bool success = !golden && !failed;
  if (success && (!slot.claimed || !SameImage(active, slot.candidate))) {
    return false;
  }
  slot.outcome = slot.candidate;
  slot.reason = success ? 0U : config::kReasonInstallFailed;
  slot.report = success;
  return true;
}

}  // namespace

bool SlotValid(const Slot& slot) {
  if (!HeadersValid(slot) || !OutcomeValid(slot) || !LayoutValid(slot)) {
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
  uint8_t* layout = &payload[kSlotHeaderPayloadBytes];
  iw::core::StoreLittleEndian32(layout, slot.raw_layout.staged);
  iw::core::StoreLittleEndian32(layout + 4U, slot.raw_layout.golden);
  iw::core::StoreLittleEndian32(layout + 8U, slot.raw_layout.data_start);
  memcpy(layout + 12U, slot.raw_layout.golden_header.bytes,
         config::kHeaderSize);
  for (size_t index = 0U; index < kHeaderCount; ++index) {
    if (images[index]->present) {
      memcpy(&payload[kSlotFieldBytes + (index * config::kHeaderSize)],
             images[index]->bytes, config::kHeaderSize);
    }
  }
  return FotaStatus::kOk;
}

FotaStatus DecodeSlot(const uint8_t* payload, uint32_t device,
                      uint8_t key_version, Slot& slot) {
  if (payload == nullptr) {
    return FotaStatus::kInvalidArgument;
  }
  const uint8_t flags = payload[0];
  if ((flags >= kFlagLimit) ||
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
  decoded.report = decoded.outcome.present && (decoded.reason == 0U);
  const uint8_t* layout = &payload[kSlotHeaderPayloadBytes];
  decoded.raw_layout.staged = iw::core::LoadLittleEndian32(layout);
  decoded.raw_layout.golden = iw::core::LoadLittleEndian32(layout + 4U);
  decoded.raw_layout.data_start = iw::core::LoadLittleEndian32(layout + 8U);
  decoded.raw_layout.golden_header.present = true;
  memcpy(decoded.raw_layout.golden_header.bytes, layout + 12U,
         config::kHeaderSize);
  decoded.active_golden =
      SameImage(decoded.active, decoded.raw_layout.golden_header);
  if (!SlotValid(decoded)) {
    return FotaStatus::kStorageFailure;
  }
  slot = decoded;
  return FotaStatus::kOk;
}

FotaStatus SlotStore::Open(uint32_t device, uint8_t key_version,
                           const RawLayout* factory_layout) {
  device_ = device;
  key_version_ = key_version;
  factory_layout_ = factory_layout == nullptr ? RawLayout{} : *factory_layout;
  return journal_.Configure(kSlotPayloadBytes, kJournalVersion);
}

FotaStatus SlotStore::Load(Slot& slot, bool& present) const {
  present = false;
  if (LegacyRecordPresent()) return FotaStatus::kStorageFailure;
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
  Slot prior{};
  for (uint8_t index = 0U; index < count; ++index) {
    Slot next{};
    if (DecodeSlot(entries[index].payload, device_, key_version_, next) !=
        FotaStatus::kOk)
      return FotaStatus::kStorageFailure;
    if (index != 0U && !Follows(prior, next))
      return FotaStatus::kStorageFailure;
    prior = next;
  }
  slot = prior;
  present = true;
  return FotaStatus::kOk;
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
    prior.raw_layout = factory_layout_;
    prior.active_golden =
        SameImage(prior.active, prior.raw_layout.golden_header);
  }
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
  prior.raw_layout.staged =
      kind == SlotKind::kInstall ? config::kStorageRawLba : 0U;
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
    slot.raw_layout = factory_layout_;
    return Store(slot);
  }
  const bool pending = slot.kind == SlotKind::kInstall &&
                       !SameImage(slot.outcome, slot.candidate);
  if (pending) {
    if (!ResolveIntent(slot, active, golden, failed)) {
      return FotaStatus::kInvalidState;
    }
  } else if (!golden && !SameImage(slot.active, active)) {
    return FotaStatus::kInvalidState;
  }
  slot.active = active;
  slot.active_golden = golden;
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
