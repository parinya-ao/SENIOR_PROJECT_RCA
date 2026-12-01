#ifndef FOTA_SHARED_FOTA_SLOT_RECORD_H_
#define FOTA_SHARED_FOTA_SLOT_RECORD_H_

#include <stdint.h>

#include "protocol_constants.h"
#include "shared/fota/journal.h"
#include "shared/fota/model.h"
#include "shared/fota/packet.h"

namespace fota {

inline constexpr uint16_t kSlotFieldBytes = 21U;
inline constexpr uint16_t kSlotHeaderPayloadBytes =
    kSlotFieldBytes + (3U * config::kHeaderSize);
inline constexpr uint16_t kRawLayoutBytes = 12U + config::kHeaderSize;
inline constexpr uint16_t kSlotPayloadBytes =
    kSlotHeaderPayloadBytes + kRawLayoutBytes;

static_assert(kSlotPayloadBytes <= kJournalMaxPayload);

enum class SlotKind : uint8_t { kCheckpoint, kVerified, kInstall, kActive };
enum class BootImageChoice : uint8_t { kNone, kActive, kTarget };

struct HeaderImage {
  bool present;
  uint8_t bytes[config::kHeaderSize];
};

struct RawLayout {
  uint32_t staged;
  uint32_t golden;
  uint32_t data_start;
  HeaderImage golden_header;
};

struct Slot {
  SlotKind kind;
  HeaderImage candidate;
  HeaderImage active;
  HeaderImage outcome;
  uint32_t pages_done;
  uint32_t extent;
  uint32_t consumed;
  uint32_t staged_crc;
  RawLayout raw_layout;
  bool active_golden;
  bool report;
  bool claimed;
  uint8_t reason;
};

struct BootChoice {
  BootImageChoice image;
  HeaderImage header;
  bool claimed;
  bool active_golden;
  bool empty;
};

[[nodiscard]] bool SlotValid(const Slot& slot);
[[nodiscard]] FotaStatus EncodeSlot(const Slot& slot, uint32_t device,
                                    uint8_t key_version, uint8_t* payload);
[[nodiscard]] FotaStatus DecodeSlot(const uint8_t* payload, uint32_t device,
                                    uint8_t key_version, Slot& slot);

class SlotStore {
 public:
  [[nodiscard]] FotaStatus Open(uint32_t device, uint8_t key_version,
                                const RawLayout* factory_layout = nullptr);
  [[nodiscard]] FotaStatus Load(Slot& slot, bool& present) const;
  [[nodiscard]] FotaStatus SaveProgress(SlotKind kind,
                                        const HeaderImage& candidate,
                                        uint32_t pages_done,
                                        uint32_t staged_crc,
                                        const HeaderImage* factory);
  /// Pre-program the spare journal slot (see Journal::PrepareSpare). The result
  /// only matters for speed, so callers may ignore it.
  [[nodiscard]] FotaStatus PrepareSpare() { return journal_.PrepareSpare(); }
  [[nodiscard]] FotaStatus Inspect(BootChoice& choice) const;
  [[nodiscard]] FotaStatus Claim();
  [[nodiscard]] FotaStatus Finalize(const HeaderImage& active, bool golden,
                                    bool failed = false);
  [[nodiscard]] FotaStatus CloseIntent(bool flash_verified);

 private:
  [[nodiscard]] FotaStatus Store(const Slot& slot);

  Journal journal_;
  uint32_t device_ = 0U;
  uint8_t key_version_ = 0U;
  RawLayout factory_layout_{};
};

}  // namespace fota

#endif
