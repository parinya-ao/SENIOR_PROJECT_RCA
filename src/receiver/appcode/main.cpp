// Arduino lifecycle for the physical Receiver board.
#if defined(LORA_APP_FOTA) || defined(LORA_APP_FOTA_BOOT)
#include "shared/fota/avr_sdk.h"
#else
#include <Arduino.h>
#endif

#if !defined(LORA_ROLE_RECEIVER)
#error "Wrong board role for this entry point"
#endif

#if (defined(LORA_APP_GATEWAY) + defined(LORA_APP_RELIABLE) + \
     defined(LORA_APP_ARQ) + defined(LORA_APP_MVP) +          \
     defined(LORA_APP_REVERSE_RAW) + defined(LORA_APP_FOTA) + \
     defined(LORA_APP_FOTA_BOOT)) != 1
#error "Select exactly one firmware application"
#endif

#if defined(LORA_APP_RELIABLE)
#include "reliable.h"
namespace selected = reliable_app;
#elif defined(LORA_APP_ARQ)
#include "shared/arq/application.h"
namespace selected = arq::app;
#elif defined(LORA_APP_MVP)
#include "shared/diagnostics/mvp_app.h"
namespace selected = mvp_app;
#elif defined(LORA_APP_REVERSE_RAW)
#include "shared/diagnostics/reverse_raw_app.h"
namespace selected = reverse_raw_app;
#elif defined(LORA_APP_FOTA)
#include "receiver/fota_app.h"
namespace selected = fota_app;
#elif defined(LORA_APP_FOTA_BOOT)
#include "receiver/bootloader/fota_boot_app.h"
namespace selected = fota_boot_app;
#else
#error "Select one application for this board"
#endif

#if defined(LORA_APP_FOTA_BOOT)
constexpr uint8_t kVectorSelect = CPUINT_IVSEL_bm;
#else
constexpr uint8_t kVectorSelect = 0;
#endif

void onPreMain() { _PROTECTED_WRITE(CPUINT.CTRLA, kVectorSelect); }

void setup() { selected::Initialize(); }
void loop() { selected::Poll(); }
