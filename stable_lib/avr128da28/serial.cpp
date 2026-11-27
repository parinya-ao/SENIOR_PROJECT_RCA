// Implements the low-level UART0 register operations owned by the platform.
#include "avr128da28_serial.h"

#if defined(__AVR__)
#include <avr/io.h>
#endif

namespace iw::avr128da28 {

bool ConfigureUart0(uint32_t baud, bool receive_enabled) noexcept {
#if defined(__AVR__)
  if (baud == 0U || ((4UL * F_CPU + baud / 2U) / baud) > UINT16_MAX) {
    return false;
  }
  USART0.BAUD = static_cast<uint16_t>((4UL * F_CPU + baud / 2U) / baud);
  USART0.CTRLB = static_cast<uint8_t>(USART_TXEN_bm |
                                      (receive_enabled ? USART_RXEN_bm : 0U));
  return true;
#else
  (void)baud;
  (void)receive_enabled;
  return false;
#endif
}

bool Uart0WriteReady() noexcept {
#if defined(__AVR__)
  return (USART0.STATUS & USART_DREIF_bm) != 0U;
#else
  return false;
#endif
}

void Uart0Write(uint8_t value) noexcept {
#if defined(__AVR__)
  USART0.TXDATAL = value;
#else
  (void)value;
#endif
}

bool Uart0ReadReady() noexcept {
#if defined(__AVR__)
  return (USART0.STATUS & USART_RXCIF_bm) != 0U;
#else
  return false;
#endif
}

uint8_t Uart0Read() noexcept {
#if defined(__AVR__)
  return USART0.RXDATAL;
#else
  return 0U;
#endif
}

PlatformResult DisableUart2(uint8_t* saved_ctrla,
                            uint8_t* saved_ctrlb) noexcept {
#if defined(__AVR__)
  if (saved_ctrla == nullptr || saved_ctrlb == nullptr) {
    return PlatformResult::kInvalidArgument;
  }
  *saved_ctrla = USART2.CTRLA;
  *saved_ctrlb = USART2.CTRLB;
  USART2.CTRLB &= static_cast<uint8_t>(~(USART_RXEN_bm | USART_TXEN_bm));
  USART2.CTRLA = 0U;
  return PlatformResult::kOk;
#else
  (void)saved_ctrla;
  (void)saved_ctrlb;
  return PlatformResult::kUnsupported;
#endif
}

PlatformResult RestoreUart2(uint8_t saved_ctrla, uint8_t saved_ctrlb) noexcept {
#if defined(__AVR__)
  USART2.CTRLA = saved_ctrla;
  USART2.CTRLB = saved_ctrlb;
  return PlatformResult::kOk;
#else
  (void)saved_ctrla;
  (void)saved_ctrlb;
  return PlatformResult::kUnsupported;
#endif
}

}  // namespace iw::avr128da28
