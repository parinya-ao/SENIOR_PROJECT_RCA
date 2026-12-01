#include "shared/fota/journal.h"

#include <assert.h>
#include <string.h>

#include "crc16.h"
#include "fake_eeprom.h"

using crc::Crc16CcittFalse;

namespace {
using fota::FotaStatus;
using fota::Journal;
using fota::JournalEntry;

constexpr uint16_t kPayload = 10U;
constexpr size_t kRecord = kPayload + 8U;

void Fill(uint8_t* payload, uint8_t seed) {
  for (uint8_t index = 0U; index < kPayload; ++index) {
    payload[index] = static_cast<uint8_t>(seed + index);
  }
}

Journal Make() {
  Journal journal;
  assert(journal.Configure(kPayload, 1U) == FotaStatus::kOk);
  return journal;
}

uint8_t Latest(const Journal& journal, uint8_t* payload) {
  JournalEntry entries[2];
  uint8_t count = 0U;
  assert(journal.Read(entries, count) == FotaStatus::kOk);
  if (count != 0U) {
    memcpy(payload, entries[count - 1U].payload, kPayload);
  }
  return count;
}

void ConfigureRejectsOversizedRecords() {
  Journal journal;
  assert(journal.Configure(0U, 1U) == FotaStatus::kInvalidArgument);
  assert(journal.Configure(fota::kJournalMaxPayload + 1U, 1U) ==
         FotaStatus::kInvalidArgument);
  assert(journal.Configure(fota::kJournalMaxPayload, 1U) == FotaStatus::kOk);
}

void EmptyMediumReadsNothing() {
  fake_eeprom::Reset();
  uint8_t payload[kPayload];
  assert(Latest(Make(), payload) == 0U);
}

void SavesAlternateSlotsAndKeepGenerationOrder() {
  fake_eeprom::Reset();
  Journal journal = Make();
  uint8_t a[kPayload], b[kPayload], c[kPayload], got[kPayload];
  Fill(a, 1U);
  Fill(b, 50U);
  Fill(c, 99U);
  assert(journal.Save(a) == FotaStatus::kOk);
  assert(Latest(journal, got) == 1U && memcmp(got, a, kPayload) == 0);
  assert(journal.Save(b) == FotaStatus::kOk);
  JournalEntry entries[2];
  uint8_t count = 0U;
  assert(journal.Read(entries, count) == FotaStatus::kOk && count == 2U);
  assert(entries[0].generation == 1U && entries[1].generation == 2U);
  assert(entries[0].offset == 0U && entries[1].offset == 256U);
  assert(journal.Save(c) == FotaStatus::kOk);
  assert(journal.Read(entries, count) == FotaStatus::kOk && count == 2U);
  assert(entries[0].generation == 2U && entries[1].generation == 3U);
  assert(memcmp(entries[1].payload, c, kPayload) == 0 &&
         entries[1].offset == 0U);
}

void PowerLossAtEveryByteKeepsPriorSnapshot() {
  for (size_t cut = 0U; cut <= kRecord + 1U; ++cut) {
    fake_eeprom::Reset();
    Journal journal = Make();
    uint8_t a[kPayload], b[kPayload], got[kPayload];
    Fill(a, 1U);
    Fill(b, 77U);
    assert(journal.Save(a) == FotaStatus::kOk);
    fake_eeprom::write_budget = cut;
    const FotaStatus status = journal.Save(b);
    fake_eeprom::write_budget = SIZE_MAX;
    const uint8_t count = Latest(journal, got);
    assert(count >= 1U);
    if (status == FotaStatus::kOk) {
      assert(memcmp(got, b, kPayload) == 0);
    } else {
      assert(memcmp(got, a, kPayload) == 0);
    }
    assert(journal.Save(b) == FotaStatus::kOk);
    assert(Latest(journal, got) == 2U && memcmp(got, b, kPayload) == 0);
  }
}

void RejectsCorruptCommittedRecords() {
  uint8_t a[kPayload];
  Fill(a, 1U);
  JournalEntry entries[2];
  uint8_t count = 0U;
  for (size_t index = 0U; index < kRecord; ++index) {
    fake_eeprom::Reset();
    Journal journal = Make();
    assert(journal.Save(a) == FotaStatus::kOk);
    fake_eeprom::bytes[index] =
        static_cast<uint8_t>(fake_eeprom::bytes[index] ^ 0x01U);
    assert(journal.Read(entries, count) == FotaStatus::kStorageFailure);
    uint8_t b[kPayload];
    Fill(b, 9U);
    assert(journal.Save(b) == FotaStatus::kStorageFailure);
  }
}

void RejectsConflictingGenerationsAndExhaustion() {
  fake_eeprom::Reset();
  Journal journal = Make();
  uint8_t a[kPayload];
  Fill(a, 1U);
  assert(journal.Save(a) == FotaStatus::kOk);
  assert(journal.Save(a) == FotaStatus::kOk);
  JournalEntry entries[2];
  uint8_t count = 0U;
  fake_eeprom::bytes[256 + 1] = 3U;
  assert(journal.Read(entries, count) == FotaStatus::kStorageFailure);
  fake_eeprom::Reset();
  uint8_t record[kRecord];
  record[0] = 1U;
  record[1] = record[2] = record[3] = record[4] = 0xFFU;
  Fill(&record[5], 1U);
  const uint16_t crc = Crc16CcittFalse(record, kRecord - 3U, 0xFFFFU);
  record[kRecord - 3U] = static_cast<uint8_t>(crc & 0xFFU);
  record[kRecord - 2U] = static_cast<uint8_t>(crc >> 8U);
  record[kRecord - 1U] = 0xA5U;
  memcpy(fake_eeprom::bytes, record, kRecord);
  assert(journal.Read(entries, count) == FotaStatus::kOk && count == 1U);
  assert(entries[0].generation == 0xFFFFFFFFU);
  assert(journal.Save(a) == FotaStatus::kStorageFailure);
}

void RejectsBadMarkerAndVersion() {
  fake_eeprom::Reset();
  Journal journal = Make();
  uint8_t a[kPayload];
  Fill(a, 1U);
  assert(journal.Save(a) == FotaStatus::kOk);
  JournalEntry entries[2];
  uint8_t count = 0U;
  fake_eeprom::bytes[kRecord - 1U] = 0x00U;
  assert(journal.Read(entries, count) == FotaStatus::kStorageFailure);
  fake_eeprom::bytes[kRecord - 1U] = 0xA5U;
  Journal other;
  assert(other.Configure(kPayload, 2U) == FotaStatus::kOk);
  assert(other.Read(entries, count) == FotaStatus::kStorageFailure);
}
}  // namespace

// A checkpoint rewrites the slot that holds the record from two saves back, so
// most bytes already match. Only the differing bytes and the two markers are
// programmed.
void OnlyChangedBytesAreProgrammed() {
  fake_eeprom::Reset();
  Journal journal = Make();
  uint8_t a[kPayload], b[kPayload], c[kPayload], got[kPayload];
  Fill(a, 1U);
  Fill(b, 50U);
  memcpy(c, a, kPayload);
  c[3] = 0xEEU;
  c[7] = 0x11U;
  assert(journal.Save(a) == FotaStatus::kOk);
  assert(journal.Save(b) == FotaStatus::kOk);
  fake_eeprom::bytes_written = 0U;
  assert(journal.Save(c) == FotaStatus::kOk);
  // 2 payload bytes, 1 generation byte (3 vs 1), up to 2 CRC bytes, invalidate,
  // commit.
  assert(fake_eeprom::bytes_written <= 2U + 1U + 2U + 2U);
  assert(Latest(journal, got) == 2U && memcmp(got, c, kPayload) == 0);
}

void PowerLossWithSkippedBytesKeepsPriorSnapshot() {
  for (uint8_t erased = 0U; erased < 2U; ++erased) {
    for (size_t cut = 0U; cut <= kRecord + 1U; ++cut) {
      fake_eeprom::Reset();
      Journal journal = Make();
      uint8_t a[kPayload], b[kPayload], c[kPayload], got[kPayload];
      Fill(a, 1U);
      Fill(b, 50U);
      memcpy(c, a, kPayload);
      c[3] = 0xEEU;
      assert(journal.Save(a) == FotaStatus::kOk);
      assert(journal.Save(b) == FotaStatus::kOk);
      fake_eeprom::write_budget = cut;
      fake_eeprom::erase_on_cut = (erased != 0U);
      const FotaStatus status = journal.Save(c);
      fake_eeprom::write_budget = SIZE_MAX;
      fake_eeprom::erase_on_cut = false;
      const uint8_t count = Latest(journal, got);
      assert(count >= 1U);
      assert(memcmp(got, status == FotaStatus::kOk ? c : b, kPayload) == 0);
      assert(journal.Save(c) == FotaStatus::kOk);
      assert(Latest(journal, got) == 2U && memcmp(got, c, kPayload) == 0);
    }
  }
}

// A first save into a never-programmed slot would program the whole record
// (about 11 ms per byte). PrepareSpare does that work ahead of time, without
// the commit marker, so the first save only differs by a few bytes.
void PreparedSpareMakesTheFirstSaveCheap() {
  fake_eeprom::Reset();
  Journal journal = Make();
  uint8_t a[kPayload], b[kPayload], got[kPayload];
  Fill(a, 1U);
  memcpy(b, a, kPayload);
  b[3] = 0xEEU;
  assert(journal.Save(a) == FotaStatus::kOk);
  assert(journal.PrepareSpare() == FotaStatus::kOk);
  assert(Latest(journal, got) == 1U && memcmp(got, a, kPayload) == 0);
  assert(fake_eeprom::bytes[256U + kRecord - 1U] == 0xFFU);
  fake_eeprom::bytes_written = 0U;
  assert(journal.Save(b) == FotaStatus::kOk);
  // generation, 1 payload byte, up to 2 CRC bytes, commit marker.
  assert(fake_eeprom::bytes_written <= 1U + 1U + 2U + 1U);
  assert(Latest(journal, got) == 2U && memcmp(got, b, kPayload) == 0);
}

void PreparingTheSpareKeepsThePriorSnapshotAtEveryCut() {
  for (uint8_t erased = 0U; erased < 2U; ++erased) {
    for (size_t cut = 0U; cut <= kRecord + 1U; ++cut) {
      fake_eeprom::Reset();
      Journal journal = Make();
      uint8_t a[kPayload], b[kPayload], got[kPayload];
      Fill(a, 1U);
      Fill(b, 50U);
      assert(journal.Save(a) == FotaStatus::kOk);
      fake_eeprom::write_budget = cut;
      fake_eeprom::erase_on_cut = (erased != 0U);
      (void)journal.PrepareSpare();
      fake_eeprom::write_budget = SIZE_MAX;
      fake_eeprom::erase_on_cut = false;
      assert(Latest(journal, got) == 1U && memcmp(got, a, kPayload) == 0);
      assert(journal.Save(b) == FotaStatus::kOk);
      assert(Latest(journal, got) == 2U && memcmp(got, b, kPayload) == 0);
    }
  }
}

void PreparingTheSpareLeavesEmptyAndFullJournalsAlone() {
  fake_eeprom::Reset();
  Journal journal = Make();
  uint8_t a[kPayload], b[kPayload];
  Fill(a, 1U);
  Fill(b, 50U);
  assert(journal.PrepareSpare() == FotaStatus::kOk);
  assert(fake_eeprom::bytes_written == 0U);
  assert(journal.Save(a) == FotaStatus::kOk);
  assert(journal.Save(b) == FotaStatus::kOk);
  fake_eeprom::bytes_written = 0U;
  assert(journal.PrepareSpare() == FotaStatus::kOk);
  assert(fake_eeprom::bytes_written == 0U);
  Journal unconfigured;
  assert(unconfigured.PrepareSpare() == FotaStatus::kInvalidArgument);
}

int main() {
  ConfigureRejectsOversizedRecords();
  EmptyMediumReadsNothing();
  SavesAlternateSlotsAndKeepGenerationOrder();
  PowerLossAtEveryByteKeepsPriorSnapshot();
  OnlyChangedBytesAreProgrammed();
  PowerLossWithSkippedBytesKeepsPriorSnapshot();
  PreparedSpareMakesTheFirstSaveCheap();
  PreparingTheSpareKeepsThePriorSnapshotAtEveryCut();
  PreparingTheSpareLeavesEmptyAndFullJournalsAlone();
  RejectsCorruptCommittedRecords();
  RejectsConflictingGenerationsAndExhaustion();
  RejectsBadMarkerAndVersion();
  return 0;
}
