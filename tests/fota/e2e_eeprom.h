#ifndef FOTA_TESTS_E2E_EEPROM_H_
#define FOTA_TESTS_E2E_EEPROM_H_

#include <stddef.h>
#include <stdint.h>

namespace e2e_eeprom {

inline constexpr size_t kSize = 512U;
extern uint8_t banks[2][kSize];

void Reset();
void Select(int bank);

}  // namespace e2e_eeprom

#endif
