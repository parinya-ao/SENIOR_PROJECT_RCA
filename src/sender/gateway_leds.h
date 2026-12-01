#ifndef FOTA_SENDER_GATEWAY_LEDS_H_
#define FOTA_SENDER_GATEWAY_LEDS_H_

#include <stdint.h>

#include "shared/fota/periodic_led.h"
#include "shared/fota/transmit_led.h"

namespace fota {

/// LED1 toggles at this period while the Gateway firmware is running.
inline constexpr uint32_t kHeartbeatMs = 500U;

}  // namespace fota

#endif
