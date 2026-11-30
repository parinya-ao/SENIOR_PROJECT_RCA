#include "shared/fota/zone.h"

#include <assert.h>
#include <stdint.h>
#include <string.h>

using fota::Zone;
using fota::ZoneEntered;
using fota::ZoneOf;
using fota::ZoneOfCodeWord;

int main() {
  constexpr uint32_t kApp = fota::config::kAppStart;
  static_assert(kApp == 0x6000U, "receiver BOOT is 24 KiB");

  assert(ZoneOf(0U) == Zone::kBoot);
  assert(ZoneOf(kApp - 1U) == Zone::kBoot);
  assert(ZoneOf(kApp) == Zone::kApp);
  assert(ZoneOf(fota::config::kFlashBytes - 1U) == Zone::kApp);
  assert(ZoneOf(fota::config::kFlashBytes) == Zone::kUnknown);

  // AVR function pointers are word addresses: word 0x3000 is byte 0x6000.
  assert(ZoneOfCodeWord(0U) == Zone::kBoot);
  assert(ZoneOfCodeWord(kApp / 2U - 1U) == Zone::kBoot);
  assert(ZoneOfCodeWord(kApp / 2U) == Zone::kApp);
  assert(ZoneOfCodeWord(0xFFFFU) == Zone::kApp);

  assert(strcmp(ZoneEntered(Zone::kBoot), "Entered BOOT zone") == 0);
  assert(strcmp(ZoneEntered(Zone::kApp), "Entered APPCODE zone") == 0);
  assert(strcmp(ZoneEntered(Zone::kUnknown), "Entered UNKNOWN zone") == 0);
  return 0;
}
