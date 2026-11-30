#include "sender/sender_store.h"

#include <assert.h>
#include <string.h>

#include "fake_eeprom.h"
#include "reference_vectors.h"

namespace {
using namespace fota;

ControlContext Context() {
  ControlContext context{};
  context.device = 1U;
  context.key_version = 1U;
  memcpy(context.keys.install, fota_test::kInstallKey, kKeyBytes);
  memcpy(context.keys.status, fota_test::kStatusKey, kKeyBytes);
  return context;
}

SenderSnapshot Counter(uint32_t counter) {
  SenderSnapshot snapshot{};
  snapshot.counter = counter;
  return snapshot;
}

SenderSnapshot Pending() {
  SenderSnapshot snapshot = Counter(fota_test::kSessionId);
  snapshot.has_header = true;
  memcpy(snapshot.header, fota_test::kHeaderVector, config::kHeaderSize);
  snapshot.has_pending = true;
  memcpy(snapshot.pending, fota_test::kInstallVector, kInstallSize);
  return snapshot;
}

SenderSnapshot Result() {
  SenderSnapshot snapshot = Counter(fota_test::kSessionId);
  snapshot.has_header = true;
  memcpy(snapshot.header, fota_test::kHeaderVector, config::kHeaderSize);
  snapshot.has_result = true;
  memcpy(snapshot.result, fota_test::kStatusInstallOk, kStatusSize);
  return snapshot;
}

SenderStore Open() {
  SenderStore store;
  assert(store.Open(Context()) == FotaStatus::kOk);
  return store;
}

bool Same(const SenderSnapshot& a, const SenderSnapshot& b) {
  return a.counter == b.counter && a.has_header == b.has_header &&
         a.has_pending == b.has_pending && a.has_result == b.has_result &&
         memcmp(a.header, b.header, config::kHeaderSize) == 0 &&
         memcmp(a.pending, b.pending, kInstallSize) == 0 &&
         memcmp(a.result, b.result, kStatusSize) == 0;
}

void EmptyMediumStartsAtZero() {
  fake_eeprom::Reset();
  SenderStore store = Open();
  SenderSnapshot loaded = Counter(99U);
  assert(store.Load(loaded) == FotaStatus::kOk);
  assert(Same(loaded, Counter(0U)));
}

void CounterMustIncrease() {
  fake_eeprom::Reset();
  SenderStore store = Open();
  assert(store.Save(Counter(5U)) == FotaStatus::kOk);
  assert(store.Save(Counter(5U)) == FotaStatus::kInvalidState);
  assert(store.Save(Counter(4U)) == FotaStatus::kInvalidState);
  assert(store.Save(Counter(6U)) == FotaStatus::kOk);
  SenderSnapshot loaded{};
  assert(store.Load(loaded) == FotaStatus::kOk && loaded.counter == 6U);
}

void FullTransactionRoundTrips() {
  fake_eeprom::Reset();
  SenderStore store = Open();
  SenderSnapshot loaded{};
  assert(store.Save(Counter(fota_test::kSessionId)) == FotaStatus::kOk);
  assert(store.Save(Pending()) == FotaStatus::kOk);
  assert(store.Load(loaded) == FotaStatus::kOk && Same(loaded, Pending()));
  assert(store.Save(Counter(fota_test::kSessionId + 1U)) ==
         FotaStatus::kInvalidState);
  assert(store.Save(Result()) == FotaStatus::kOk);
  assert(store.Load(loaded) == FotaStatus::kOk && Same(loaded, Result()));
  assert(store.Save(Counter(fota_test::kSessionId + 1U)) == FotaStatus::kOk);
}

void RejectsOutOfOrderTransactions() {
  fake_eeprom::Reset();
  SenderStore store = Open();
  assert(store.Save(Result()) == FotaStatus::kInvalidState);
  assert(store.Save(Pending()) == FotaStatus::kInvalidState);
  assert(store.Save(Counter(fota_test::kSessionId)) == FotaStatus::kOk);
  assert(store.Save(Result()) == FotaStatus::kInvalidState);
  assert(store.Save(Pending()) == FotaStatus::kOk);
  assert(store.Save(Pending()) == FotaStatus::kInvalidState);
  SenderSnapshot other = Result();
  other.header[2] = static_cast<uint8_t>(other.header[2] ^ 1U);
  assert(store.Save(other) == FotaStatus::kInvalidState);
}

void RejectsUnauthenticatedPending() {
  fake_eeprom::Reset();
  SenderStore store = Open();
  assert(store.Save(Counter(fota_test::kSessionId)) == FotaStatus::kOk);
  SenderSnapshot forged = Pending();
  forged.pending[kInstallSize - 1U] =
      static_cast<uint8_t>(forged.pending[kInstallSize - 1U] ^ 1U);
  assert(store.Save(forged) != FotaStatus::kOk);
  ControlContext wrong = Context();
  wrong.keys.install[0] = static_cast<uint8_t>(wrong.keys.install[0] ^ 1U);
  SenderStore other;
  assert(other.Open(wrong) == FotaStatus::kOk);
  assert(other.Save(Pending()) != FotaStatus::kOk);
}

void PowerLossNeverLosesCommittedTransaction() {
  for (size_t cut = 0U; cut <= 260U; cut += 7U) {
    fake_eeprom::Reset();
    SenderStore store = Open();
    assert(store.Save(Counter(fota_test::kSessionId)) == FotaStatus::kOk);
    fake_eeprom::write_budget = cut;
    const FotaStatus status = store.Save(Pending());
    fake_eeprom::write_budget = SIZE_MAX;
    SenderSnapshot loaded{};
    assert(store.Load(loaded) == FotaStatus::kOk);
    assert(Same(loaded, status == FotaStatus::kOk
                            ? Pending()
                            : Counter(fota_test::kSessionId)));
    assert(store.Save(Pending()) == (status == FotaStatus::kOk
                                         ? FotaStatus::kInvalidState
                                         : FotaStatus::kOk));
  }
}

void TamperedMediumIsRejected() {
  fake_eeprom::Reset();
  SenderStore store = Open();
  assert(store.Save(Counter(fota_test::kSessionId)) == FotaStatus::kOk);
  assert(store.Save(Pending()) == FotaStatus::kOk);
  SenderSnapshot loaded{};
  for (size_t index = 5U; index < 5U + 238U; index += 3U) {
    uint8_t saved[fake_eeprom::kSize];
    memcpy(saved, fake_eeprom::bytes, sizeof saved);
    fake_eeprom::bytes[256U + index] =
        static_cast<uint8_t>(fake_eeprom::bytes[256U + index] ^ 0x20U);
    assert(store.Load(loaded) != FotaStatus::kOk);
    memcpy(fake_eeprom::bytes, saved, sizeof saved);
  }
  assert(store.Load(loaded) == FotaStatus::kOk);
}
}  // namespace

int main() {
  EmptyMediumStartsAtZero();
  CounterMustIncrease();
  FullTransactionRoundTrips();
  RejectsOutOfOrderTransactions();
  RejectsUnauthenticatedPending();
  PowerLossNeverLosesCommittedTransaction();
  TamperedMediumIsRejected();
  return 0;
}
