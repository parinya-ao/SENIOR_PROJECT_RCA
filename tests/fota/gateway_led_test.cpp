#include <assert.h>
#include <stdint.h>

#include "sender/gateway_leds.h"

int main() {
  fota::TransmitLed tx;
  assert(!tx.on());  // idle: off

  tx.Done();  // a completion without a start never lights the LED
  assert(!tx.on());

  tx.Started();
  assert(tx.on());
  tx.Started();  // a second start while sending stays on
  assert(tx.on());

  tx.Done();
  assert(!tx.on());

  // The heartbeat is a visible, non-zero period that toggles once per deadline.
  static_assert(fota::kHeartbeatMs >= 100U && fota::kHeartbeatMs <= 1000U);
  fota::PeriodicLed beat(fota::kHeartbeatMs);
  beat.Begin(0U);
  assert(!beat.Poll(fota::kHeartbeatMs - 1U));
  assert(beat.Poll(fota::kHeartbeatMs) && beat.on());
  assert(beat.Poll(2U * fota::kHeartbeatMs) && !beat.on());
}
