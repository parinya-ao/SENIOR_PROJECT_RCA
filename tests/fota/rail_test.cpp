#include <assert.h>
#include <stdint.h>

#include "avr128da28_rail.h"

using avr128da28::RampActiveLowRailOn;

namespace {

struct Event {
  char kind;  // S = OUTSET, C = OUTCLR, D = DIR, W = delay
  uint8_t value;
};

constexpr uint16_t kCapacity = 4200U;
Event events[kCapacity];
uint16_t count = 0U;

void Record(char kind, uint8_t value) {
  assert(count < kCapacity);
  events[count++] = {kind, value};
}

class Register {
 public:
  Register(char kind, uint8_t initial) : kind_(kind), value_(initial) {}
  Register& operator=(uint8_t value) {
    value_ = value;
    Record(kind_, value);
    return *this;
  }
  Register& operator|=(uint8_t value) {
    value_ = static_cast<uint8_t>(value_ | value);
    Record(kind_, value);
    return *this;
  }
  uint8_t value() const { return value_; }

 private:
  char kind_;
  uint8_t value_;
};

struct FakePort {
  Register OUTSET{'S', 0U};
  Register OUTCLR{'C', 0U};
  Register DIR{'D', 0x81U};
};

void RecordDelay(uint8_t loops) { Record('W', loops); }

}  // namespace

int main() {
  constexpr uint8_t kMask = 0x40U;
  FakePort port;
  RampActiveLowRailOn(port, kMask, RecordDelay);

  // Rail is parked off (high) before the pin becomes an output, and only the
  // masked bit of DIR changes.
  assert(events[0].kind == 'S' && events[0].value == kMask);
  assert(events[1].kind == 'D' && events[1].value == kMask);
  assert(port.DIR.value() == 0xC1U);

  uint16_t index = 2U;
  uint32_t delay_total = 0U;
  for (uint8_t width = 1U; width <= 64U; ++width) {
    for (uint8_t period = 0U; period < 16U; ++period) {
      assert(events[index].kind == 'C' && events[index].value == kMask);
      assert(events[index + 1U].kind == 'W' &&
             events[index + 1U].value == width);
      assert(events[index + 2U].kind == 'S' &&
             events[index + 2U].value == kMask);
      assert(events[index + 3U].kind == 'W' &&
             events[index + 3U].value == 68U - width);
      delay_total += 68U;
      index = static_cast<uint16_t>(index + 4U);
    }
  }
  // The pin ends driven low (rail on) and nothing follows.
  assert(events[index].kind == 'C' && events[index].value == kMask);
  assert(index + 1U == count);

  uint16_t sets = 0U;
  uint16_t clears = 0U;
  for (uint16_t i = 0U; i < count; ++i) {
    if (events[i].kind == 'S') ++sets;
    if (events[i].kind == 'C') ++clears;
  }
  assert(sets == 1025U && clears == 1025U);
  assert(delay_total == 64U * 16U * 68U);
}
