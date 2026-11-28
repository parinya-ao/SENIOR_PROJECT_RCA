#ifndef FOTA_SHARED_FOTA_POLICY_H_
#define FOTA_SHARED_FOTA_POLICY_H_

#include <stdint.h>

namespace fota {

/// Firmware-version anti-rollback. An authenticated image may replace the
/// active one only if its version is strictly higher. This adds no persistent
/// state: `active` is read from the active header already held in the journal.
/// Golden recovery leaves version 0 active, so older images are accepted again
/// after a recovery; closing that gap would need new persistent state.
/// @param enabled `[fota.policy] anti_rollback`.
/// @param has_active True when the journal holds an active header.
/// @param active Firmware version of the active header.
/// @param offered Firmware version of the offered header.
/// @return True when the offered image must be rejected.
constexpr bool RollsBack(bool enabled, bool has_active, uint32_t active,
                         uint32_t offered) {
  return enabled && has_active && offered <= active;
}

}  // namespace fota

#endif
