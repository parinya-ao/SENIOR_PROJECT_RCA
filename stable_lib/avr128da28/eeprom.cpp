// Implements bounded EEPROM reads and verified slot writes for boot state.
#include "avr128da28_eeprom.h"

#if defined(__AVR__)
#include <avr/interrupt.h>
#include <avr/xmega.h>
#endif

namespace avr128da28 {

#if defined(__AVR__)
static_assert(MAPPED_EEPROM_SIZE == DeviceLayout::kEepromBytes,
              "AVR128DA28 EEPROM geometry must remain 512 bytes");
#endif

#if defined(__AVR__)
namespace {

// Interrupts are off only for the CCP-unlocked command write. The 11 ms
// programming wait runs with them as the caller left them, so the millis() tick
// is not lost (it was: one pending TCB flag stood for up to 11 missed ticks per
// byte).
template <uint8_t kCommand>
inline void NvmCommand() noexcept {
  const uint8_t sreg = SREG;
  cli();
  _PROTECTED_WRITE_SPM(NVMCTRL.CTRLA, kCommand);
  SREG = sreg;
}

}  // namespace
#endif

PlatformResult ReadEeprom(uint16_t offset, uint8_t* destination,
                          uint16_t length) noexcept {
#if defined(__AVR__)
  if (destination == nullptr || offset > DeviceLayout::kEepromBytes ||
      length > DeviceLayout::kEepromBytes - offset) {
    return PlatformResult::kInvalidArgument;
  }
  for (uint16_t index = 0U; index < length; ++index) {
    // P10-AVR-001: this volatile pointer is the AVR memory-mapped EEPROM
    // boundary.
    destination[index] = *reinterpret_cast<volatile const uint8_t*>(
        MAPPED_EEPROM_START + offset + index);  // P10-AVR-001
  }
  return PlatformResult::kOk;
#else
  (void)offset;
  (void)destination;
  (void)length;
  return PlatformResult::kUnsupported;
#endif
}

PlatformResult WriteEepromVerified(uint16_t offset, const uint8_t* source,
                                   uint16_t length) noexcept {
#if defined(__AVR__)
  if (source == nullptr || offset > DeviceLayout::kEepromBytes ||
      length > DeviceLayout::kEepromBytes - offset) {
    return PlatformResult::kInvalidArgument;
  }
  for (uint16_t index = 0U; index < length; ++index) {
    NvmCommand<NVMCTRL_CMD_EEERWR_gc>();
    // P10-AVR-001: write through the AVR memory-mapped EEPROM window.
    *reinterpret_cast<volatile uint8_t*>(MAPPED_EEPROM_START + offset +
                                         index) =  // P10-AVR-001
        source[index];
    bool ready = false;
    for (uint32_t poll = 0U; poll < (F_CPU / 1000UL) * 12UL / 4UL + 1UL;
         ++poll) {
      if ((NVMCTRL.STATUS & NVMCTRL_ERROR_gm) != 0U) {
        NVMCTRL.STATUS = NVMCTRL_ERROR_gm;
        NvmCommand<NVMCTRL_CMD_NONE_gc>();
        return PlatformResult::kHardwareError;
      }
      if ((NVMCTRL.STATUS & NVMCTRL_EEBUSY_bm) == 0U) {
        ready = true;
        break;
      }
    }
    if (!ready) {
      NvmCommand<NVMCTRL_CMD_NONE_gc>();
      return PlatformResult::kBusy;
    }
    NvmCommand<NVMCTRL_CMD_NONE_gc>();
    // P10-AVR-001: verify through the same memory-mapped EEPROM window.
    if (*reinterpret_cast<volatile uint8_t*>(MAPPED_EEPROM_START + offset +
                                             index) !=
        source[index]) {  // P10-AVR-001
      return PlatformResult::kVerifyFailed;
    }
  }
  return PlatformResult::kOk;
#else
  (void)offset;
  (void)source;
  (void)length;
  return PlatformResult::kUnsupported;
#endif
}

}  // namespace avr128da28
