#ifndef FOTA_SHARED_FOTA_AVR_SDK_H_
#define FOTA_SHARED_FOTA_AVR_SDK_H_

// AVR GCC 7 treats -isystem headers as C linkage on this target.
#pragma GCC diagnostic push
#pragma GCC diagnostic ignored "-Wconversion"
#pragma GCC diagnostic ignored "-Wsign-conversion"
#pragma GCC diagnostic ignored "-Wpedantic"
#pragma GCC diagnostic ignored "-Wshadow"
#include <Arduino.h>
#include <SPI.h>
#if defined(LORA_ROLE_RECEIVER)
#include <SD.h>
#include <raw-storage.h>
#endif
#if defined(LORA_APP_FOTA)
#include <lora.h>
#endif
#pragma GCC diagnostic pop

#endif
