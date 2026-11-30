#include <assert.h>
#include <stdint.h>

#include "shared/fota/periodic_led.h"

int main() {
  fota::PeriodicLed slow(2000U);
  slow.Begin(50U);
  assert(!slow.on() && !slow.Poll(2049U));
  assert(slow.Poll(2050U) && slow.on());
  assert(!slow.Poll(2050U) && slow.on());
  assert(slow.Poll(10050U) && !slow.on());
  assert(!slow.Poll(12049U));
  assert(slow.Poll(12050U) && slow.on());

  fota::PeriodicLed fast(200U);
  fast.Begin(UINT32_MAX - 99U);
  assert(!fast.Poll(99U));
  assert(fast.Poll(100U) && fast.on());
  assert(!fast.Poll(100U));

  fota::PeriodicLed disabled(0U);
  disabled.Begin(0U);
  assert(!disabled.Poll(UINT32_MAX) && !disabled.on());
}
