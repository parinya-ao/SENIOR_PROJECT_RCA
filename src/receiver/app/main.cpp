// Arduino lifecycle for the Receiver application image.
#include "receiver/app/fota_app.h"
#include "shared/fota/avr_sdk.h"

#if !defined(LORA_ROLE_RECEIVER)
#error "Wrong board role for this entry point"
#endif

// Application vectors are selected by clearing IVSEL; the bootloader sets it.
void onPreMain() { _PROTECTED_WRITE(CPUINT.CTRLA, 0); }

// Replaces DxCore's default, which software-resets when RSTFR is clear. The
// bootloader already read and cleared RSTFR and saved the cause in GPR0, and
// the application is only ever entered by its jump, so that default would
// restart into the bootloader forever. Keep the saved cause unless a real reset
// left one.
void init_reset_flags() {
  const uint8_t flags = RSTCTRL.RSTFR;
  if (flags != 0U) {
    RSTCTRL.RSTFR = flags;
    GPR_GPR0 = flags;
  }
}

void setup() { fota_app::Initialize(); }
void loop() { fota_app::Poll(); }
