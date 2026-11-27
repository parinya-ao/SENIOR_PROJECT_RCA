// Implements platform-level peripheral and reset diagnostics used by HIL.
#include "avr128da28_device.h"
#include "avr128da28_diagnostics.h"

#if defined(__AVR__)
#include <Arduino.h>
#include <SPI.h>
#if !defined(NVM_HIL)
#include <Wire.h>
#endif
#endif

namespace iw::avr128da28 {

bool CheckTwiRouting() noexcept {
#if defined(__AVR__) && defined(TWI0) && !defined(NVM_HIL)
#if defined(TWI1)
  if (!Wire.swap(0U)) {
    return false;
  }
#endif
  PORTA.OUTSET = PIN2_bm | PIN3_bm;
  Wire.begin();
  Wire.flush();
  // P10-AVR-001: this register member is only available in the AVR build.
  // cppcheck-suppress syntaxError
  const bool twi_enabled = (TWI0.MCTRLA & TWI_ENABLE_bm) != 0U;
  const bool passed = (PORTA.OUT & (PIN2_bm | PIN3_bm)) == 0U && twi_enabled;
  Wire.end();
  return passed;
#else
  return false;
#endif
}

bool CheckSpiHostRouting() noexcept {
#if defined(__AVR__)
  if (ConfigureSpiRoute() != PlatformResult::kOk) return false;
  SPI.begin();
  const uint8_t route = PORTMUX.SPIROUTEA & PORTMUX_SPI1_gm;
  const bool passed =
      route == PORTMUX_SPI1_DEFAULT_gc && (SPI1.CTRLB & SPI_SSD_bm) != 0U;
  SPI.end();
  return passed;
#else
  return false;
#endif
}

bool CheckUsartDefaults() noexcept {
#if defined(__AVR__)
  Serial.begin(115200);
  const bool passed =
      (USART0.CTRLA & 0x10U) == 0U && (USART0.CTRLB & 0x06U) == 0U;
  Serial.end();
  return passed;
#else
  return false;
#endif
}

bool CheckTimerRouting() noexcept {
#if defined(__AVR__)
#if defined(TCA1)
  return false;
#else
  return (PORTMUX.TCDROUTEA & PORTMUX_TCD0_gm) == 0U;
#endif
#else
  return false;
#endif
}

bool CheckResetCrcConfiguration() noexcept {
#if defined(__AVR__)
  return (FUSE.SYSCFG0 & FUSE_CRCSRC_gm) == CRCSRC_NOCRC_gc;
#else
  return false;
#endif
}

}  // namespace iw::avr128da28
