#ifndef IW_AVR128DA28_SERIAL_H_
#define IW_AVR128DA28_SERIAL_H_

// Declares the platform-owned UART0 register operations.
#include <stdint.h>

#include "avr128da28_device.h"

#if defined(__AVR__) && !defined(__AVR_AVR128DA28__)
#error "This project supports AVR128DA28 only."
#endif

namespace iw::avr128da28 {

// Configures UART0 for the requested baud rate and receive direction.
[[nodiscard]] bool ConfigureUart0(uint32_t baud, bool receive_enabled) noexcept;

// Reports whether UART0 can accept another transmit byte.
[[nodiscard]] bool Uart0WriteReady() noexcept;

// Writes one byte to UART0 after the caller has observed write readiness.
void Uart0Write(uint8_t value) noexcept;

// Reports whether UART0 has a byte available to read.
[[nodiscard]] bool Uart0ReadReady() noexcept;

// Reads one byte from UART0 after the caller has observed read readiness.
uint8_t Uart0Read() noexcept;

// Disables/restores UART2 and returns the two control bytes needed to restore
// the previous state.
[[nodiscard]] PlatformResult DisableUart2(uint8_t* saved_ctrla,
                                          uint8_t* saved_ctrlb) noexcept;
[[nodiscard]] PlatformResult RestoreUart2(uint8_t saved_ctrla,
                                          uint8_t saved_ctrlb) noexcept;

}  // namespace iw::avr128da28

#endif  // IW_AVR128DA28_SERIAL_H_
