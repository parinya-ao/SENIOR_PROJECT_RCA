// Implements the AVR128DA28 RTC and sleep-controller errata workarounds.
#include "avr128da28_sleep.h"

#if defined(__AVR__)

#include <avr/interrupt.h>
#include <avr/io.h>

#include "avr128da28_device.h"

namespace avr128da28 {

namespace {

// P10-ISR-001: the RTC ISR updates this volatile handoff counter.
volatile uint32_t g_rtc_ticks = 0U;
constexpr uint16_t kRtcReadyPollLimit = 4096U;

}  // namespace

void InitializeRtc() noexcept {
  for (uint16_t poll = 0U; poll < kRtcReadyPollLimit; ++poll) {
    if (RTC.STATUS == 0U) {
      break;
    }
  }
  if (RTC.STATUS != 0U) {
    return;
  }
  RTC.CLKSEL = RTC_CLKSEL_OSC32K_gc;
  RTC.PITINTCTRL = RTC_PI_bm;
  RTC.PITCTRLA = RTC_PERIOD_CYC32768_gc | RTC_PITEN_bm;
  ResetRtcTicks();
}

void ConfigureStandbySleep() noexcept {
  (void)WriteSleepControl(SLPCTRL_SMODE_PDOWN_gc);
}

void EnterStandbySleep() noexcept {
  (void)WriteSleepControl(SLPCTRL_SMODE_PDOWN_gc | SLPCTRL_SEN_bm);
  __asm__ __volatile__("sleep" ::: "memory");
  (void)WriteSleepControl(SLPCTRL_SMODE_PDOWN_gc);
}

uint32_t ReadRtcTicks() noexcept { return g_rtc_ticks; }

void ResetRtcTicks() noexcept {
  const uint8_t saved_status = SREG;
  cli();
  g_rtc_ticks = 0U;
  SREG = saved_status;
}

void IncrementRtcTicks() noexcept { ++g_rtc_ticks; }

}  // namespace avr128da28

using avr128da28::IncrementRtcTicks;

ISR(RTC_PIT_vect) {
  RTC.PITINTFLAGS = RTC_PI_bm;
  IncrementRtcTicks();
}

#endif  // defined(__AVR__)
