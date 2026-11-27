#ifndef IW_AVR128DA28_EEPROM_H_
#define IW_AVR128DA28_EEPROM_H_

// Declares bounded, verified EEPROM access for AVR128DA28 boot state.
#include <stdint.h>

#include "avr128da28_device.h"

namespace iw::avr128da28 {

// Writes and reads back bounded EEPROM bytes one at a time. A partial write
// returns a hardware/busy/verification error; callers must treat the journal
// slot as uncommitted in that case.
[[nodiscard]] PlatformResult WriteEepromVerified(uint16_t offset,
                                                 const uint8_t* source,
                                                 uint16_t length) noexcept;

// Reads length bytes from EEPROM into destination after validating the full
// range against the generated device geometry.
[[nodiscard]] PlatformResult ReadEeprom(uint16_t offset, uint8_t* destination,
                                        uint16_t length) noexcept;

}  // namespace iw::avr128da28

#endif  // IW_AVR128DA28_EEPROM_H_
