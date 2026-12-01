#ifndef FOTA_SHARED_FOTA_JOURNAL_H_
#define FOTA_SHARED_FOTA_JOURNAL_H_

#include <stdint.h>

#include "fota_memory_layout.h"
#include "protocol_constants.h"
#include "shared/fota/model.h"

namespace fota {

inline constexpr uint16_t kJournalEepromBytes = FOTA_EEPROM_BYTES;
inline constexpr uint16_t kJournalSlotBytes =
    kJournalEepromBytes / config::kEepromJournalSlots;
inline constexpr uint16_t kJournalHeaderBytes = 5U;
inline constexpr uint16_t kJournalTrailerBytes = 3U;
inline constexpr uint16_t kJournalMaxPayload =
    kJournalSlotBytes - kJournalHeaderBytes - kJournalTrailerBytes;
inline constexpr uint8_t kJournalCommitted = config::kEepromCommitMarker;
inline constexpr uint8_t kJournalErased = 0xFFU;

struct JournalEntry {
  uint32_t generation;
  uint16_t offset;
  uint8_t version;
  uint8_t payload[kJournalMaxPayload];
};

class Journal {
 public:
  [[nodiscard]] FotaStatus Configure(uint16_t payload_size, uint8_t version);
  [[nodiscard]] FotaStatus Read(JournalEntry* entries, uint8_t& count) const;
  [[nodiscard]] FotaStatus Save(const uint8_t* payload);
  /// Pre-program the unused slot with the active record, leaving its commit
  /// marker erased, so the next Save differs by a few bytes instead of the
  /// whole record. Never changes what Read reports. Run it outside any
  /// operation deadline.
  [[nodiscard]] FotaStatus PrepareSpare();
  /// Distinguish a factory journal from an interrupted first write.
  [[nodiscard]] bool IsErased() const;

 private:
  [[nodiscard]] FotaStatus ReadSlot(uint16_t base, JournalEntry& entry,
                                    bool& present) const;
  [[nodiscard]] FotaStatus WriteRecord(uint16_t base, uint32_t generation,
                                       const uint8_t* payload);

  uint16_t payload_size_ = 0U;
  uint8_t version_ = 0U;
  bool configured_ = false;
};

}  // namespace fota

#endif
