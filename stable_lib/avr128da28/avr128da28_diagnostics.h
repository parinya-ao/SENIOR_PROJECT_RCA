#ifndef IW_AVR128DA28_DIAGNOSTICS_H_
#define IW_AVR128DA28_DIAGNOSTICS_H_

// Declares target-side peripheral and reset diagnostics used by HIL checks.
#include <stdint.h>

#if defined(__AVR__) && !defined(__AVR_AVR128DA28__)
#error "This project supports AVR128DA28 only."
#endif

namespace iw::avr128da28 {

// These checks are the target-side errata HIL seam. They keep register and
// protected-peripheral inspection in the platform owner while allowing the
// fixture to report a compact result mask over EEPROM.
[[nodiscard]] bool CheckTwiRouting() noexcept;
// Checks the SPI host route and protected peripheral setup.
[[nodiscard]] bool CheckSpiHostRouting() noexcept;
// Checks UART defaults expected by the board firmware.
[[nodiscard]] bool CheckUsartDefaults() noexcept;
// Checks timer routing used by the board support package.
[[nodiscard]] bool CheckTimerRouting() noexcept;
// Checks that reset-time CRC configuration is present and explicit.
[[nodiscard]] bool CheckResetCrcConfiguration() noexcept;

}  // namespace iw::avr128da28

#endif  // IW_AVR128DA28_DIAGNOSTICS_H_
