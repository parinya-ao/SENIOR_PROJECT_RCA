// Implements AVR128DA28 reset, interrupt, watchdog, and protected-register
// mechanics that must not leak into application libraries.
#include "avr128da28_device.h"

#if defined(__AVR__)
#include <avr/interrupt.h>
#include <avr/wdt.h>
#include <avr/xmega.h>
#endif

namespace iw::avr128da28 {
namespace {

// P10-AVR-001: the platform owner retains decoded silicon revision state.
Revision revision{};

#if defined(__AVR__)
void ConfigureWatchdog(uint8_t period) noexcept {
  // WDT uses a separate clock domain and may be fuse-locked.
  for (uint16_t poll = 0U; poll < UINT16_MAX; ++poll) {
    if (!(WDT.STATUS & WDT_SYNCBUSY_bm)) {
      if (!(WDT.STATUS & WDT_LOCK_bm)) _PROTECTED_WRITE(WDT.CTRLA, period);
      return;
    }
  }
}
#endif

}  // namespace

PlatformResult Init() noexcept {
#if defined(__AVR__)
  revision.raw_revision_id = SYSCFG.REVID;
  // DS80000882F identifies the silicon revision in the high/low nibbles.
  revision.major = static_cast<uint8_t>(revision.raw_revision_id >> 4U);
  revision.minor = static_cast<uint8_t>(revision.raw_revision_id & 0x0FU);
  if (FUSE.BOOTSIZE != DeviceLayout::kBootSizePages ||
      FUSE.CODESIZE != DeviceLayout::kCodeSizePages) {
    return PlatformResult::kForbidden;
  }
  return PlatformResult::kOk;
#else
  return PlatformResult::kUnsupported;
#endif
}

Revision GetRevision() noexcept { return revision; }

PlatformResult EnforceSpiHost(SPI_t* spi) noexcept {
#if defined(__AVR__)
  if (spi == nullptr) {
    return PlatformResult::kInvalidArgument;
  }
  spi->CTRLB |= SPI_SSD_bm;
  return PlatformResult::kOk;
#else
  (void)spi;
  return PlatformResult::kUnsupported;
#endif
}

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

void DisableInterrupts() noexcept {
#if defined(__AVR__)
  cli();
#endif
}

void EnableInterrupts() noexcept {
#if defined(__AVR__)
  sei();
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

void SelectBootVectorTable() noexcept {
#if defined(__AVR__)
  _PROTECTED_WRITE(CPUINT.CTRLA, CPUINT_IVSEL_bm);
#endif
}

void SelectApplicationVectorTable() noexcept {
#if defined(__AVR__)
  _PROTECTED_WRITE(CPUINT.CTRLA, 0U);
#endif
}

[[noreturn]] void EnterApplication() noexcept {
#if defined(__AVR__)
  if constexpr (generated::kHasApplicationCode) {
    if (FUSE.BOOTSIZE == DeviceLayout::kBootSizePages &&
        FUSE.CODESIZE == DeviceLayout::kCodeSizePages) {
      SelectApplicationVectorTable();
      const auto entry_word =
          static_cast<uint16_t>(DeviceLayout::kApplicationStart / 2U);
      reinterpret_cast<void (*)()>(entry_word)();
    }
  }
#endif
  // Remain here if there is no APPCODE or its entry unexpectedly returns.
  while (true) {
  }
}

void ConfigureTrialWatchdog() noexcept {
#if defined(__AVR__)
  ConfigureWatchdog(WDT_PERIOD_2KCLK_gc);
#endif
}

void ConfigureApplicationWatchdog() noexcept {
#if defined(__AVR__)
  ConfigureWatchdog(WDT_PERIOD_8KCLK_gc);
#endif
}

void ResetWatchdog() noexcept {
#if defined(__AVR__)
  wdt_reset();
#endif
}

void SoftwareReset() noexcept {
#if defined(__AVR__)
  _PROTECTED_WRITE(RSTCTRL.SWRR, RSTCTRL_SWRST_bm);
#endif
}

uint8_t ReadAndClearResetCause() noexcept {
#if defined(__AVR__)
  const uint8_t cause = RSTCTRL.RSTFR;
  RSTCTRL.RSTFR = cause;
  return cause;
#else
  return 0U;
#endif
}

PlatformResult PrepareTwiEnable(PORT_t* port, uint8_t sda_mask,
                                uint8_t scl_mask) noexcept {
#if defined(__AVR__)
  if (port == nullptr || (sda_mask & scl_mask) != 0U) {
    return PlatformResult::kInvalidArgument;
  }
  port->OUTCLR = static_cast<uint8_t>(sda_mask | scl_mask);
  return PlatformResult::kOk;
#else
  (void)port;
  (void)sda_mask;
  (void)scl_mask;
  return PlatformResult::kUnsupported;
#endif
}

PlatformResult SetTwiHold(TWI_t* twi, TwiHold hold) noexcept {
#if defined(__AVR__)
  if (twi == nullptr) {
    return PlatformResult::kInvalidArgument;
  }
  // DS80000882F swaps the named SDAHOLD encodings in silicon.
  const uint8_t encoded =
      hold == TwiHold::k50Ns ? TWI_SDAHOLD_300NS_gc : TWI_SDAHOLD_50NS_gc;
  twi->CTRLA = static_cast<uint8_t>((twi->CTRLA & ~TWI_SDAHOLD_gm) | encoded);
  return PlatformResult::kOk;
#else
  (void)twi;
  (void)hold;
  return PlatformResult::kUnsupported;
#endif
}

PlatformResult RecoverTwi(TWI_t* twi) noexcept {
#if defined(__AVR__)
  if (twi == nullptr) {
    return PlatformResult::kInvalidArgument;
  }
  const uint8_t ctrla = twi->MCTRLA;
  twi->MCTRLA = 0U;
  twi->MSTATUS = TWI_BUSSTATE_IDLE_gc;
  twi->MCTRLA = ctrla;
  return PlatformResult::kOk;
#else
  (void)twi;
  return PlatformResult::kUnsupported;
#endif
}

PlatformResult EnterUsartActive(USART_t* usart) noexcept {
#if defined(__AVR__)
  if (usart == nullptr) {
    return PlatformResult::kInvalidArgument;
  }
  usart->CTRLA &= static_cast<uint8_t>(~USART_SFDEN_bm);
  return PlatformResult::kOk;
#else
  (void)usart;
  return PlatformResult::kUnsupported;
#endif
}

}  // namespace iw::avr128da28
