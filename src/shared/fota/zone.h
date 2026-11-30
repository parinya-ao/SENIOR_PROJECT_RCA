#ifndef FOTA_SHARED_FOTA_ZONE_H_
#define FOTA_SHARED_FOTA_ZONE_H_

// Which flash zone a code address lies in. Each image logs the zone it finds
// itself in from its own code address, not the zone it was built for, so a
// misplaced image shows up in the log.
#include <stdint.h>

#include "fota_memory_layout.h"

namespace fota {

enum class Zone : uint8_t { kBoot, kApp, kUnknown };

constexpr Zone ZoneOf(uint32_t byte_address) {
  if (byte_address < config::kBootBytes) return Zone::kBoot;
  if (byte_address < config::kFlashBytes) return Zone::kApp;
  return Zone::kUnknown;
}

/// AVR function pointers hold word addresses; the zone limits are bytes.
constexpr Zone ZoneOfCodeWord(uint16_t word_address) {
  return ZoneOf(static_cast<uint32_t>(word_address) * 2U);
}

inline const char* ZoneEntered(Zone zone) {
  if (zone == Zone::kBoot) return "Entered BOOT zone";
  if (zone == Zone::kApp) return "Entered APPCODE zone";
  return "Entered UNKNOWN zone";
}

}  // namespace fota

#endif  // FOTA_SHARED_FOTA_ZONE_H_
