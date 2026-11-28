#ifndef FOTA_SENDER_SENDER_STORE_H_
#define FOTA_SENDER_SENDER_STORE_H_

#include <stdint.h>

#include "protocol_constants.h"
#include "shared/fota/control.h"
#include "shared/fota/journal.h"
#include "shared/fota/model.h"

namespace fota {

inline constexpr uint16_t kSenderPayloadBytes =
    4U + 1U + config::kHeaderSize + kInstallSize + kStatusSize;

static_assert(kSenderPayloadBytes <= kJournalMaxPayload);

struct SenderSnapshot {
  uint32_t counter;
  bool has_header;
  uint8_t header[config::kHeaderSize];
  bool has_pending;
  uint8_t pending[kInstallSize];
  bool has_result;
  uint8_t result[kStatusSize];
};

class SenderStore {
 public:
  [[nodiscard]] FotaStatus Open(const ControlContext& control);
  [[nodiscard]] FotaStatus Load(SenderSnapshot& snapshot) const;
  [[nodiscard]] FotaStatus Save(const SenderSnapshot& snapshot);

 private:
  Journal journal_;
  ControlContext control_{};
};

}  // namespace fota

#endif
