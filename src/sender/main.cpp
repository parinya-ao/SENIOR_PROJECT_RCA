// Arduino lifecycle for the Sender board.
#include "sender/fota_app.h"
#include "shared/fota/avr_sdk.h"

#if !defined(LORA_ROLE_SENDER)
#error "Wrong board role for this entry point"
#endif

// The Sender has no bootloader: interrupts stay on the application vectors.
void onPreMain() { _PROTECTED_WRITE(CPUINT.CTRLA, 0); }

void setup() { fota_app::Initialize(); }
void loop() { fota_app::Poll(); }
