#include "avr128da28_device.h"

#if defined(__AVR__)
#include <avr/interrupt.h>
#include <avr/wdt.h>
#endif

namespace iw::avr128da28 {

PlatformResult WriteSleepControl(uint8_t value) noexcept {
#if defined(__AVR__)
  // DS80000882F's protected SLPCTRL write requires the instruction spacing
  // below; keep the workaround in the sole AVR platform owner.
  __asm__ __volatile__("nop\n\tsts %0, %1"
                       :
                       : "n"(_SFR_MEM_ADDR(SLPCTRL_CTRLA)), "r"(value)
                       : "memory");
  return PlatformResult::kOk;
#else
  (void)value;
  return PlatformResult::kUnsupported;
#endif
}

uint8_t SaveAndDisableInterrupts() noexcept {
#if defined(__AVR__)
  const uint8_t saved_status = SREG;
  cli();
  return saved_status;
#else
  return 0U;
#endif
}

void RestoreInterruptState(uint8_t saved_status) noexcept {
#if defined(__AVR__)
  SREG = saved_status;
#else
  (void)saved_status;
#endif
}

void ResetWatchdog() noexcept {
#if defined(__AVR__)
  wdt_reset();
#endif
}

}  // namespace iw::avr128da28
