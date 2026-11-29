#ifndef FOTA_SHARED_RAIL_RAMP_H_
#define FOTA_SHARED_RAIL_RAMP_H_
#include <avr/io.h>
#include <stdint.h>
#include <util/delay_basic.h>

namespace fota {

/// Switches an active-low rail enable on with a growing pulse width, about 50
/// ms in total at 4 MHz. A hard switch-on charged the rail capacitance from the
/// UART-powered board's supply in one step, collapsed VDD below POR and dropped
/// the UPDI link (measured on the Receiver board). The pin ends driven low.
inline void RampRailOn(PORT_t& port, uint8_t mask) {
  port.OUTSET = mask;
  port.DIR |= mask;
  for (uint8_t width = 1U; width <= 64U; ++width) {
    for (uint8_t period = 0U; period < 16U; ++period) {
      port.OUTCLR = mask;
      _delay_loop_1(width);
      port.OUTSET = mask;
      _delay_loop_1(static_cast<uint8_t>(68U - width));
    }
  }
  port.OUTCLR = mask;
}

}  // namespace fota

#endif  // FOTA_SHARED_RAIL_RAMP_H_
