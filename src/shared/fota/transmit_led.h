#ifndef FOTA_SHARED_FOTA_TRANSMIT_LED_H_
#define FOTA_SHARED_FOTA_TRANSMIT_LED_H_

namespace fota {

/// LED2 follows one LoRa transmission: on from start to completion, else off.
class TransmitLed {
 public:
  void Started() { on_ = true; }
  void Done() { on_ = false; }
  bool on() const { return on_; }

 private:
  bool on_ = false;
};

}  // namespace fota

#endif
