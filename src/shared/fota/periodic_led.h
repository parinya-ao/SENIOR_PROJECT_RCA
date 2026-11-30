#ifndef FOTA_SHARED_FOTA_PERIODIC_LED_H_
#define FOTA_SHARED_FOTA_PERIODIC_LED_H_

#include <stdint.h>

namespace fota {

/// Poll-driven LED state with at most one transition per call.
class PeriodicLed {
 public:
  /// A zero interval disables transitions.
  explicit constexpr PeriodicLed(uint32_t interval) : interval_(interval) {}

  /// Start in the off state and schedule from the supplied timestamp.
  void Begin(uint32_t now) {
    last_ = now;
    on_ = false;
  }

  /// Return true once per observed deadline, even after a late poll.
  bool Poll(uint32_t now) {
    if (interval_ == 0U || now - last_ < interval_) return false;
    last_ = now;
    on_ = !on_;
    return true;
  }

  /// Return the logical state for the board's active-low output.
  bool on() const { return on_; }

 private:
  uint32_t interval_;
  uint32_t last_ = 0U;
  bool on_ = false;
};

}  // namespace fota

#endif
