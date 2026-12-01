// Arduino lifecycle for the Receiver bootloader image.
#include "receiver/bootloader/fota_boot_app.h"
#include "shared/fota/avr_sdk.h"

#if !defined(LORA_ROLE_RECEIVER)
#error "Wrong board role for this entry point"
#endif

// The bootloader owns the interrupt vectors in the BOOT section.
void onPreMain() { _PROTECTED_WRITE(CPUINT.CTRLA, CPUINT_IVSEL_bm); }

void setup() { fota_boot_app::Initialize(); }
void loop() { fota_boot_app::Poll(); }
