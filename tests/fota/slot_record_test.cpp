#include "shared/fota/slot_record.h"

#include <assert.h>
#include <string.h>

#include "fake_eeprom.h"

namespace {
using namespace fota;

constexpr uint32_t kDevice = 1U;
constexpr uint8_t kKeyVersion = 1U;

HeaderImage MakeHeader(uint32_t session, uint32_t size, uint8_t tag) {
  HeaderPacket packet{};
  packet.session_id = session;
  packet.firmware_size = size;
  packet.firmware_version = session;
  packet.image_crc32 = session * 3U;
  memset(packet.image_hmac, tag, sizeof packet.image_hmac);
  HeaderImage image{};
  image.present = true;
  assert(EncodeHeader(packet, image.bytes, sizeof image.bytes) ==
         FotaStatus::kOk);
  return image;
}

bool SameHeader(const HeaderImage& a, const HeaderImage& b) {
  return (a.present == b.present) &&
         (!a.present || memcmp(a.bytes, b.bytes, sizeof a.bytes) == 0);
}

RawLayout Layout() {
  return {0U, config::kStorageGoldenLba, config::kStorageRawLba,
          MakeHeader(1U, 400U, 7U)};
}

SlotStore Open() {
  fake_eeprom::Reset();
  SlotStore store;
  const RawLayout layout = Layout();
  assert(store.Open(kDevice, kKeyVersion, &layout) == FotaStatus::kOk);
  return store;
}

Slot Staged(SlotKind kind, const HeaderImage& candidate,
            const HeaderImage& active, uint32_t consumed) {
  Slot slot{};
  slot.kind = kind;
  slot.candidate = candidate;
  slot.active = active;
  slot.pages_done = 2U;
  slot.extent = 1024U;
  slot.consumed = consumed;
  slot.staged_crc = 0xA1B2C3D4U;
  slot.raw_layout = Layout();
  slot.raw_layout.staged =
      kind == SlotKind::kInstall ? config::kStorageRawLba : 0U;
  return slot;
}

void EncodeDecodeRoundTrip() {
  const HeaderImage candidate = MakeHeader(9U, 1000U, 1U);
  const HeaderImage active = MakeHeader(4U, 500U, 2U);
  Slot slot = Staged(SlotKind::kVerified, candidate, active, 4U);
  uint8_t payload[kSlotPayloadBytes];
  assert(EncodeSlot(slot, kDevice, kKeyVersion, payload) == FotaStatus::kOk);
  Slot decoded{};
  assert(DecodeSlot(payload, kDevice, kKeyVersion, decoded) == FotaStatus::kOk);
  assert(decoded.kind == SlotKind::kVerified && decoded.pages_done == 2U &&
         decoded.extent == 1024U);
  assert(decoded.consumed == 4U && decoded.staged_crc == 0xA1B2C3D4U &&
         !decoded.claimed);
  assert(SameHeader(decoded.candidate, candidate) &&
         SameHeader(decoded.active, active) && !decoded.outcome.present);
  assert(DecodeSlot(payload, kDevice + 1U, kKeyVersion, decoded) ==
         FotaStatus::kStorageFailure);
  assert(DecodeSlot(payload, kDevice, kKeyVersion + 1U, decoded) ==
         FotaStatus::kStorageFailure);
  payload[0] = 0xC0U;
  assert(DecodeSlot(payload, kDevice, kKeyVersion, decoded) ==
         FotaStatus::kStorageFailure);
}

void ValidityRules() {
  const HeaderImage candidate = MakeHeader(9U, 1000U, 1U);
  const HeaderImage active = MakeHeader(4U, 500U, 2U);
  assert(SlotValid(Staged(SlotKind::kCheckpoint, candidate, active, 4U)));
  Slot slot = Staged(SlotKind::kCheckpoint, candidate, active, 9U);
  assert(!SlotValid(slot));
  slot = Staged(SlotKind::kVerified, candidate, active, 4U);
  slot.pages_done = 1U;
  assert(!SlotValid(slot));
  slot = Staged(SlotKind::kInstall, candidate, active, 9U);
  assert(SlotValid(slot));
  slot.claimed = true;
  assert(SlotValid(slot));
  slot = Staged(SlotKind::kVerified, candidate, active, 4U);
  slot.claimed = true;
  assert(!SlotValid(slot));
  slot = Staged(SlotKind::kCheckpoint, candidate, active, 4U);
  slot.extent = 512U;
  assert(!SlotValid(slot));
  slot = Staged(SlotKind::kCheckpoint, candidate, active, 4U);
  slot.candidate.present = false;
  assert(!SlotValid(slot));
  Slot idle{};
  idle.kind = SlotKind::kActive;
  idle.active = active;
  idle.raw_layout = Layout();
  assert(SlotValid(idle));
  idle.pages_done = 1U;
  assert(!SlotValid(idle));
  idle.pages_done = 0U;
  idle.outcome = candidate;
  idle.consumed = 8U;
  assert(!SlotValid(idle));
  idle.consumed = 9U;
  idle.report = true;
  assert(SlotValid(idle));
  idle.reason = 2U;
  assert(!SlotValid(idle));
  idle.report = false;
  assert(SlotValid(idle));
}

void ProgressIsMonotonicAndGuardsInstall() {
  SlotStore store = Open();
  const HeaderImage candidate = MakeHeader(9U, 1000U, 1U);
  const HeaderImage factory = MakeHeader(4U, 500U, 2U);
  Slot slot{};
  bool present = true;
  assert(store.Load(slot, present) == FotaStatus::kOk && !present);
  assert(store.SaveProgress(SlotKind::kCheckpoint, candidate, 1U, 0x11U,
                            &factory) == FotaStatus::kOk);
  assert(store.Load(slot, present) == FotaStatus::kOk && present);
  assert(slot.kind == SlotKind::kCheckpoint && slot.pages_done == 1U &&
         slot.consumed == 0U && slot.extent == 1024U);
  assert(SameHeader(slot.active, factory));
  assert(store.SaveProgress(SlotKind::kInstall, candidate, 2U, 0x22U,
                            &factory) == FotaStatus::kInvalidState);
  assert(store.SaveProgress(SlotKind::kCheckpoint, candidate, 2U, 0x22U,
                            &factory) == FotaStatus::kOk);
  assert(store.SaveProgress(SlotKind::kVerified, candidate, 2U, 0x22U,
                            &factory) == FotaStatus::kOk);
  assert(store.SaveProgress(SlotKind::kInstall, candidate, 2U, 0x22U,
                            &factory) == FotaStatus::kOk);
  assert(store.Load(slot, present) == FotaStatus::kOk &&
         slot.kind == SlotKind::kInstall && slot.consumed == 9U);
  assert(store.SaveProgress(SlotKind::kInstall, candidate, 2U, 0x22U,
                            &factory) == FotaStatus::kOk);
  assert(store.SaveProgress(SlotKind::kCheckpoint, candidate, 2U, 0x22U,
                            &factory) == FotaStatus::kInvalidState);
  const HeaderImage other = MakeHeader(10U, 1000U, 3U);
  assert(store.SaveProgress(SlotKind::kInstall, other, 2U, 0x22U, &factory) ==
         FotaStatus::kInvalidState);
}

void InstallClaimFinalizeCloseSequence() {
  SlotStore store = Open();
  const HeaderImage candidate = MakeHeader(9U, 1000U, 1U);
  const HeaderImage factory = MakeHeader(4U, 500U, 2U);
  assert(store.SaveProgress(SlotKind::kCheckpoint, candidate, 2U, 0x22U,
                            &factory) == FotaStatus::kOk);
  assert(store.SaveProgress(SlotKind::kVerified, candidate, 2U, 0x22U,
                            &factory) == FotaStatus::kOk);
  BootChoice choice{};
  assert(store.Inspect(choice) == FotaStatus::kOk &&
         choice.image == BootImageChoice::kActive);
  assert(SameHeader(choice.header, factory) && !choice.claimed);
  assert(store.Claim() == FotaStatus::kInvalidState);
  assert(store.SaveProgress(SlotKind::kInstall, candidate, 2U, 0x22U,
                            &factory) == FotaStatus::kOk);
  assert(store.Inspect(choice) == FotaStatus::kOk &&
         choice.image == BootImageChoice::kTarget);
  assert(SameHeader(choice.header, candidate) && !choice.claimed);
  assert(store.Finalize(candidate, false) == FotaStatus::kInvalidState);
  assert(store.Claim() == FotaStatus::kOk);
  assert(store.Claim() == FotaStatus::kInvalidState);
  assert(store.Inspect(choice) == FotaStatus::kOk && choice.claimed);
  assert(store.Finalize(factory, false) == FotaStatus::kInvalidState);
  assert(store.Finalize(candidate, false) == FotaStatus::kOk);
  Slot slot{};
  bool present = false;
  assert(store.Load(slot, present) == FotaStatus::kOk &&
         SameHeader(slot.active, candidate));
  assert(SameHeader(slot.outcome, candidate) && slot.reason == 0U &&
         slot.report);
  assert(!slot.active_golden);
  assert(store.Inspect(choice) == FotaStatus::kOk &&
         choice.image == BootImageChoice::kActive);
  assert(SameHeader(choice.header, candidate));
  assert(store.CloseIntent(false) == FotaStatus::kInvalidState);
  assert(store.CloseIntent(true) == FotaStatus::kOk);
  assert(store.Load(slot, present) == FotaStatus::kOk &&
         slot.kind == SlotKind::kActive && !slot.candidate.present);
  assert(slot.consumed == 9U && SameHeader(slot.outcome, candidate));
}

void GoldenRecoveryReportsFailure() {
  SlotStore store = Open();
  const HeaderImage candidate = MakeHeader(9U, 1000U, 1U);
  const HeaderImage golden = MakeHeader(1U, 400U, 7U);
  const HeaderImage factory = MakeHeader(4U, 500U, 2U);
  assert(store.SaveProgress(SlotKind::kCheckpoint, candidate, 2U, 0x22U,
                            &factory) == FotaStatus::kOk);
  assert(store.SaveProgress(SlotKind::kVerified, candidate, 2U, 0x22U,
                            &golden) == FotaStatus::kOk);
  assert(store.SaveProgress(SlotKind::kInstall, candidate, 2U, 0x22U,
                            &golden) == FotaStatus::kOk);
  assert(store.Finalize(golden, true) == FotaStatus::kOk);
  Slot slot{};
  bool present = false;
  assert(store.Load(slot, present) == FotaStatus::kOk);
  assert(slot.reason == 2U && !slot.report && SameHeader(slot.active, golden) &&
         SameHeader(slot.outcome, candidate));
  assert(slot.kind == SlotKind::kInstall && slot.active_golden &&
         slot.consumed == 9U);
  const HeaderImage authorized = MakeHeader(10U, 600U, 1U);
  assert(store.CloseIntent(true) == FotaStatus::kOk);
  HeaderImage rollback = authorized;
  HeaderPacket old{};
  assert(DecodeHeader(rollback.bytes, sizeof rollback.bytes, old) ==
         FotaStatus::kOk);
  old.firmware_version = 3U;
  assert(EncodeHeader(old, rollback.bytes, sizeof rollback.bytes) ==
         FotaStatus::kOk);
  assert(store.SaveProgress(SlotKind::kCheckpoint, rollback, 2U, 0x22U,
                            nullptr) == FotaStatus::kOk);
  assert(store.SaveProgress(SlotKind::kCheckpoint, authorized, 2U, 0x22U,
                            nullptr) == FotaStatus::kInvalidState);
  const HeaderImage next = MakeHeader(11U, 600U, 1U);
  assert(store.SaveProgress(SlotKind::kCheckpoint, next, 2U, 0x22U, nullptr) ==
         FotaStatus::kOk);
}

void RejectsLegacyWithoutMigration() {
  for (size_t cut = 0U; cut <= 195U; ++cut) {
    SlotStore store = Open();
    const HeaderImage active = MakeHeader(4U, 500U, 2U);
    const HeaderImage target = MakeHeader(9U, 1000U, 1U);
    Slot original = Staged(SlotKind::kVerified, target, active, 4U);
    uint8_t payload[kSlotPayloadBytes];
    assert(EncodeSlot(original, kDevice, kKeyVersion, payload) ==
           FotaStatus::kOk);
    Journal legacy;
    assert(legacy.Configure(177U, 1U) == FotaStatus::kOk);
    assert(legacy.Save(payload) == FotaStatus::kOk);
    uint8_t saved[256];
    memcpy(saved, fake_eeprom::bytes, sizeof saved);
    Slot loaded{};
    bool present = false;
    assert(store.Load(loaded, present) == FotaStatus::kStorageFailure);
    assert(store.SaveProgress(SlotKind::kInstall, target, 2U, 0x22U, nullptr) ==
           FotaStatus::kStorageFailure);
    assert(memcmp(saved, fake_eeprom::bytes, sizeof saved) == 0);
  }
}

void PowerLossDuringClaimKeepsEitherStateNeverBoth() {
  for (size_t cut = 0U; cut < 260U; cut += 5U) {
    SlotStore store = Open();
    const HeaderImage candidate = MakeHeader(9U, 1000U, 1U);
    const HeaderImage factory = MakeHeader(4U, 500U, 2U);
    assert(store.SaveProgress(SlotKind::kCheckpoint, candidate, 2U, 0x22U,
                              &factory) == FotaStatus::kOk);
    assert(store.SaveProgress(SlotKind::kVerified, candidate, 2U, 0x22U,
                              &factory) == FotaStatus::kOk);
    assert(store.SaveProgress(SlotKind::kInstall, candidate, 2U, 0x22U,
                              &factory) == FotaStatus::kOk);
    fake_eeprom::write_budget = cut;
    const FotaStatus claimed = store.Claim();
    fake_eeprom::write_budget = SIZE_MAX;
    Slot slot{};
    bool present = false;
    assert(store.Load(slot, present) == FotaStatus::kOk && present);
    assert(slot.kind == SlotKind::kInstall &&
           slot.claimed == (claimed == FotaStatus::kOk));
  }
}
}  // namespace

int main() {
  EncodeDecodeRoundTrip();
  ValidityRules();
  ProgressIsMonotonicAndGuardsInstall();
  InstallClaimFinalizeCloseSequence();
  GoldenRecoveryReportsFailure();
  RejectsLegacyWithoutMigration();
  PowerLossDuringClaimKeepsEitherStateNeverBoth();
  return 0;
}
