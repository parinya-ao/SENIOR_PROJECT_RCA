#ifndef IW_AVR128DA28_RAIL_H_
#define IW_AVR128DA28_RAIL_H_

/// @file
/// Soft-start for the active-low load-switch enables (LoRa rail, SD rail).
#include <stdint.h>

#if defined(__AVR__)
#include <avr/io.h>
#include <util/delay_basic.h>
#endif

namespace iw::avr128da28 {

/// Pulse-width steps of the ramp; the low time grows 1..kRailRampSteps loops.
constexpr uint8_t kRailRampSteps = 64U;
/// Switching periods held at each step.
constexpr uint8_t kRailRampPeriodsPerStep = 16U;
/// Loops per period (low time plus high time). Must exceed kRailRampSteps so
/// every period keeps a high phase.
constexpr uint8_t kRailRampFrameLoops = 68U;
static_assert(kRailRampFrameLoops > kRailRampSteps, "high phase must remain");

/// Target-independent ramp. `Port` provides OUTSET, OUTCLR and DIR registers;
/// `delay_loop(n)` waits n delay-loop counts (3 CPU cycles each on AVR). The
/// pin is parked high (rail off) before it becomes an output, and ends low.
template <typename Port, typename DelayLoop>
void RampActiveLowRailOn(Port& port, uint8_t mask,
                         DelayLoop delay_loop) noexcept {
  port.OUTSET = mask;
  port.DIR |= mask;
  for (uint8_t width = 1U; width <= kRailRampSteps; ++width) {
    for (uint8_t period = 0U; period < kRailRampPeriodsPerStep; ++period) {
      port.OUTCLR = mask;
      delay_loop(width);
      port.OUTSET = mask;
      delay_loop(static_cast<uint8_t>(kRailRampFrameLoops - width));
    }
  }
  port.OUTCLR = mask;
}

#if defined(__AVR__)
/// Switches an active-low rail enable on with a growing pulse width, about 50
/// ms in total at 4 MHz. A hard switch-on charged the rail capacitance from the
/// UART-powered board's supply in one step, collapsed VDD below POR and dropped
/// the UPDI link (measured on the Receiver board). The pin ends driven low.
inline void RampRailOn(PORT_t& port, uint8_t mask) noexcept {
  RampActiveLowRailOn(port, mask, [](uint8_t loops) { _delay_loop_1(loops); });
}
#endif

}  // namespace iw::avr128da28

#endif  // IW_AVR128DA28_RAIL_H_
