#include "shared/fota/journal.h"

#include <string.h>

#include "avr128da28_device.h"
#include "avr128da28_eeprom.h"
#include "byte_codec.h"
#include "crc16.h"

using avr128da28::ReadEeprom;
using avr128da28::WriteEepromVerified;
using core::LoadLittleEndian16;
using core::LoadLittleEndian32;
using core::StoreLittleEndian16;
using core::StoreLittleEndian32;
using crc::Crc16CcittFalse;

namespace fota {
namespace {

using avr128da28::PlatformResult;

constexpr uint16_t kSlotOffsets[2] = {0U, kJournalSlotBytes};

bool Done(PlatformResult result) { return result == PlatformResult::kOk; }

// Program only bytes that differ. A matching byte is already what a verified
// write would leave, and each programmed byte costs one erase-write (about 11
// ms on the AVR128DA28). The caller's order (invalidate first, commit last) is
// unchanged.
bool WriteChanged(uint16_t offset, const uint8_t* data, uint16_t length) {
  for (uint16_t index = 0U; index < length; ++index) {
    const uint16_t at = static_cast<uint16_t>(offset + index);
    uint8_t current = 0U;
    if (!Done(ReadEeprom(at, &current, 1U))) {
      return false;
    }
    if ((current != data[index]) &&
        !Done(WriteEepromVerified(at, &data[index], 1U))) {
      return false;
    }
  }
  return true;
}

}  // namespace

FotaStatus Journal::Configure(uint16_t payload_size, uint8_t version) {
  if ((payload_size == 0U) || (payload_size > kJournalMaxPayload)) {
    return FotaStatus::kInvalidArgument;
  }
  payload_size_ = payload_size;
  version_ = version;
  configured_ = true;
  return FotaStatus::kOk;
}

FotaStatus Journal::ReadSlot(uint16_t base, JournalEntry& entry,
                             bool& present) const {
  const uint16_t trailer =
      static_cast<uint16_t>(base + kJournalHeaderBytes + payload_size_);
  uint8_t head[kJournalHeaderBytes];
  uint8_t tail[kJournalTrailerBytes];
  present = false;
  if (!Done(ReadEeprom(trailer, tail, kJournalTrailerBytes))) {
    return FotaStatus::kStorageFailure;
  }
  if (tail[2] == kJournalErased) {
    return FotaStatus::kOk;
  }
  if ((tail[2] != kJournalCommitted) ||
      !Done(ReadEeprom(base, head, kJournalHeaderBytes)) ||
      !Done(ReadEeprom(static_cast<uint16_t>(base + kJournalHeaderBytes),
                       entry.payload, payload_size_))) {
    return FotaStatus::kStorageFailure;
  }
  if (head[0] != version_) return FotaStatus::kStorageFailure;
  const uint16_t seed =
      Crc16CcittFalse(head, kJournalHeaderBytes, config::kCrc16Initial);
  const uint16_t crc = Crc16CcittFalse(entry.payload, payload_size_, seed);
  const uint32_t generation = LoadLittleEndian32(&head[1]);
  if ((generation == 0U) || (crc != LoadLittleEndian16(tail))) {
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
  StoreLittleEndian32(&head[1], generation);
  const uint16_t seed =
      Crc16CcittFalse(head, kJournalHeaderBytes, config::kCrc16Initial);
  StoreLittleEndian16(tail, Crc16CcittFalse(payload, payload_size_, seed));
  const uint16_t trailer =
      static_cast<uint16_t>(base + kJournalHeaderBytes + payload_size_);
  tail[2] = kJournalErased;
  const bool invalidated =
      WriteChanged(static_cast<uint16_t>(trailer + 2U), &tail[2], 1U);
  const bool body =
      invalidated && WriteChanged(base, head, kJournalHeaderBytes) &&
      WriteChanged(static_cast<uint16_t>(base + kJournalHeaderBytes), payload,
                   payload_size_) &&
      WriteChanged(trailer, tail, 2U);
  if (!body) {
    return FotaStatus::kStorageFailure;
  }
  const uint8_t committed = kJournalCommitted;
  return WriteChanged(static_cast<uint16_t>(trailer + 2U), &committed, 1U)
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

FotaStatus Journal::PrepareSpare() {
  if (!configured_) {
    return FotaStatus::kInvalidArgument;
  }
  JournalEntry entries[2];
  uint8_t count = 0U;
  const FotaStatus read = Read(entries, count);
  if ((read != FotaStatus::kOk) || (count != 1U)) {
    return read;  // nothing to copy, or both slots already hold records
  }
  const uint16_t from = entries[0].offset;
  const uint16_t to =
      (from == kSlotOffsets[0]) ? kSlotOffsets[1] : kSlotOffsets[0];
  // Head, payload and CRC16 only. The commit marker stays erased, so the spare
  // reads as absent at every point and a power cut cannot make it live.
  const uint16_t length =
      static_cast<uint16_t>(kJournalHeaderBytes + payload_size_ + 2U);
  uint8_t chunk[32];
  for (uint16_t done = 0U; done < length; done += sizeof chunk) {
    const uint16_t size = ((length - done) < sizeof chunk)
                              ? static_cast<uint16_t>(length - done)
                              : static_cast<uint16_t>(sizeof chunk);
    if (!Done(ReadEeprom(static_cast<uint16_t>(from + done), chunk, size)) ||
        !WriteChanged(static_cast<uint16_t>(to + done), chunk, size)) {
      return FotaStatus::kStorageFailure;
    }
  }
  return FotaStatus::kOk;
}

bool Journal::IsErased() const {
  uint8_t bytes[32];
  for (uint16_t offset = 0U; offset < kJournalEepromBytes;
       offset += sizeof bytes) {
    if (!Done(ReadEeprom(offset, bytes, sizeof bytes))) return false;
    for (const uint8_t byte : bytes) {
      if (byte != kJournalErased) return false;
    }
  }
  return true;
}

}  // namespace fota
