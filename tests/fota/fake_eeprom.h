#ifndef FOTA_TESTS_FAKE_EEPROM_H_
#define FOTA_TESTS_FAKE_EEPROM_H_

#include <stddef.h>
#include <stdint.h>

namespace fake_eeprom {

inline constexpr size_t kSize = 512U;
extern uint8_t bytes[kSize];
extern size_t write_budget;
extern size_t bytes_written;
// An interrupted byte program leaves the cell erased (0xFF), the state between
// erase and write.
extern bool erase_on_cut;

void Reset();

}  // namespace fake_eeprom

#endif
