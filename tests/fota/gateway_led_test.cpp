#include <assert.h>
#include <stdint.h>

#include "sender/gateway_leds.h"

int main() {
  // The heartbeat is a visible, non-zero period that toggles once per deadline.
  static_assert(fota::kHeartbeatMs >= 100U && fota::kHeartbeatMs <= 1000U);
  fota::PeriodicLed beat(fota::kHeartbeatMs);
  beat.Begin(0U);
  assert(!beat.Poll(fota::kHeartbeatMs - 1U));
  assert(beat.Poll(fota::kHeartbeatMs) && beat.on());
  assert(beat.Poll(2U * fota::kHeartbeatMs) && !beat.on());
}
