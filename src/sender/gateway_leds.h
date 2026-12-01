#ifndef FOTA_SENDER_GATEWAY_LEDS_H_
#define FOTA_SENDER_GATEWAY_LEDS_H_

#include <stdint.h>

#include "shared/fota/periodic_led.h"

namespace fota {

/// LED1 toggles at this period while the Gateway firmware is running.
inline constexpr uint32_t kHeartbeatMs = 500U;

/// LED2 follows one LoRa transmission: on from start to completion, else off.
class TransmitLed {
 public:
  void Started() { on_ = true; }
  void Done() { on_ = false; }
  bool on() const { return on_; }

 private:
  bool on_ = false;
};

}  // namespace fota

#endif
