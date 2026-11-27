#include "shared/fota/journal.h"

#include <string.h>

#include "avr128da28_eeprom.h"
#include "byte_codec.h"
#include "crc16.h"

namespace fota {
namespace {

using iw::avr128da28::PlatformResult;

constexpr uint16_t kSlotOffsets[2] = {0U, kJournalSlotBytes};

bool Done(PlatformResult result) { return result == PlatformResult::kOk; }

}  // namespace

FotaStatus Journal::Configure(uint16_t payload_size, uint8_t version,
                              uint16_t legacy_size) {
  if ((payload_size == 0U) || (payload_size > kJournalMaxPayload) ||
      (legacy_size >= payload_size) || (legacy_size != 0U && version < 2U)) {
    return FotaStatus::kInvalidArgument;
  }
  payload_size_ = payload_size;
  prefix_size_ = legacy_size == 0U ? payload_size : legacy_size;
  version_ = version;
  configured_ = true;
  return FotaStatus::kOk;
}

FotaStatus Journal::ReadSlot(uint16_t base, JournalEntry& entry,
                             bool& present) const {
  // Keep the commit marker at the legacy offset so a torn migration has one
  // visibility boundary.
  const uint16_t trailer =
      static_cast<uint16_t>(base + kJournalHeaderBytes + prefix_size_);
  uint8_t head[kJournalHeaderBytes];
  uint8_t tail[kJournalTrailerBytes];
  present = false;
  if (!Done(iw::avr128da28::ReadEeprom(trailer, tail, kJournalTrailerBytes))) {
    return FotaStatus::kStorageFailure;
  }
  if (tail[2] == kJournalErased) {
    return FotaStatus::kOk;
  }
  if ((tail[2] != kJournalCommitted) ||
      !Done(iw::avr128da28::ReadEeprom(base, head, kJournalHeaderBytes)) ||
      !Done(iw::avr128da28::ReadEeprom(
          static_cast<uint16_t>(base + kJournalHeaderBytes), entry.payload,
          prefix_size_))) {
    return FotaStatus::kStorageFailure;
  }
  const bool current = head[0] == version_;
  if (!current && (prefix_size_ == payload_size_ || head[0] != version_ - 1U)) {
    return FotaStatus::kStorageFailure;
  }
  const uint16_t extension =
      static_cast<uint16_t>(payload_size_ - prefix_size_);
  if (current && extension != 0U &&
      !Done(iw::avr128da28::ReadEeprom(
          static_cast<uint16_t>(trailer + kJournalTrailerBytes),
          entry.payload + prefix_size_, extension))) {
    return FotaStatus::kStorageFailure;
  }
  const uint16_t seed = iw::crc::Crc16CcittFalse(head, kJournalHeaderBytes,
                                                 config::kCrc16Initial);
  const uint16_t crc = iw::crc::Crc16CcittFalse(
      entry.payload, current ? payload_size_ : prefix_size_, seed);
  const uint32_t generation = iw::core::LoadLittleEndian32(&head[1]);
  if ((generation == 0U) || (crc != iw::core::LoadLittleEndian16(tail))) {
    return FotaStatus::kStorageFailure;
  }
  entry.generation = generation;
  entry.offset = base;
  entry.version = head[0];
  present = true;
  return FotaStatus::kOk;
}

FotaStatus Journal::Read(JournalEntry* entries, uint8_t& count) const {
  if (!configured_ || (entries == nullptr)) {
    return FotaStatus::kInvalidArgument;
  }
  count = 0U;
  for (const uint16_t base : kSlotOffsets) {
    bool present = false;
    const FotaStatus status = ReadSlot(base, entries[count], present);
    if (status != FotaStatus::kOk) {
      count = 0U;
      return status;
    }
    if (present) {
      ++count;
    }
  }
  if (count == 2U) {
    if (entries[0].generation > entries[1].generation) {
      JournalEntry swap = entries[0];
      entries[0] = entries[1];
      entries[1] = swap;
    }
    if ((entries[1].generation - entries[0].generation) != 1U ||
        entries[1].version < entries[0].version) {
      count = 0U;
      return FotaStatus::kStorageFailure;
    }
  }
  return FotaStatus::kOk;
}

FotaStatus Journal::WriteRecord(uint16_t base, uint32_t generation,
                                const uint8_t* payload) {
  uint8_t head[kJournalHeaderBytes];
  uint8_t tail[kJournalTrailerBytes];
  head[0] = version_;
  iw::core::StoreLittleEndian32(&head[1], generation);
  const uint16_t seed = iw::crc::Crc16CcittFalse(head, kJournalHeaderBytes,
                                                 config::kCrc16Initial);
  iw::core::StoreLittleEndian16(
      tail, iw::crc::Crc16CcittFalse(payload, payload_size_, seed));
  const uint16_t trailer =
      static_cast<uint16_t>(base + kJournalHeaderBytes + prefix_size_);
  const uint16_t extension =
      static_cast<uint16_t>(payload_size_ - prefix_size_);
  tail[2] = kJournalErased;
  const bool invalidated = Done(iw::avr128da28::WriteEepromVerified(
      static_cast<uint16_t>(trailer + 2U), &tail[2], 1U));
  const bool body =
      invalidated &&
      Done(iw::avr128da28::WriteEepromVerified(base, head,
                                               kJournalHeaderBytes)) &&
      Done(iw::avr128da28::WriteEepromVerified(
          static_cast<uint16_t>(base + kJournalHeaderBytes), payload,
          prefix_size_)) &&
      (extension == 0U ||
       Done(iw::avr128da28::WriteEepromVerified(
           static_cast<uint16_t>(trailer + kJournalTrailerBytes),
           payload + prefix_size_, extension))) &&
      Done(iw::avr128da28::WriteEepromVerified(trailer, tail, 2U));
  if (!body) {
    return FotaStatus::kStorageFailure;
  }
  const uint8_t committed = kJournalCommitted;
  return Done(iw::avr128da28::WriteEepromVerified(
             static_cast<uint16_t>(trailer + 2U), &committed, 1U))
             ? FotaStatus::kOk
             : FotaStatus::kStorageFailure;
}

FotaStatus Journal::Save(const uint8_t* payload) {
  if (!configured_ || (payload == nullptr)) {
    return FotaStatus::kInvalidArgument;
  }
  JournalEntry entries[2];
  uint8_t count = 0U;
  const FotaStatus read = Read(entries, count);
  if (read != FotaStatus::kOk) {
    return read;
  }
  uint16_t base = kSlotOffsets[0];
  uint32_t generation = 0U;
  if (count != 0U) {
    const JournalEntry& active = entries[count - 1U];
    generation = active.generation;
    base =
        (active.offset == kSlotOffsets[0]) ? kSlotOffsets[1] : kSlotOffsets[0];
  }
  if (generation == UINT32_MAX) {
    return FotaStatus::kStorageFailure;
  }
  const FotaStatus written = WriteRecord(base, generation + 1U, payload);
  if (written != FotaStatus::kOk) {
    return written;
  }
  const FotaStatus verify = Read(entries, count);
  if ((verify != FotaStatus::kOk) || (count == 0U) ||
      (memcmp(entries[count - 1U].payload, payload, payload_size_) != 0)) {
    return FotaStatus::kStorageFailure;
  }
  return FotaStatus::kOk;
}

bool Journal::IsErased() const {
  uint8_t bytes[32];
  for (uint16_t offset = 0U; offset < kJournalEepromBytes;
       offset += sizeof bytes) {
    if (!Done(iw::avr128da28::ReadEeprom(offset, bytes, sizeof bytes)))
      return false;
    for (const uint8_t byte : bytes) {
      if (byte != kJournalErased) return false;
    }
  }
  return true;
}

}  // namespace fota
