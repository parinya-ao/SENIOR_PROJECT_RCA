#include <Arduino.h>
#include <SD.h>
#include <SPI.h>
#include <avr/wdt.h>
#include <lora.h>
#include <raw-storage.h>
#include <string.h>

#include "avr128da28_provisioning.h"
#include "receiver/fota_app.h"
#include "generated/lora_receiver_board.h"
#include "generated/lora_shared_config.h"
#include "generated/radio_915_config.h"
#include "receiver/fota_runner.h"
#include "shared/diagnostics/role_log.h"

#ifndef FOTA_APP_VERSION
#define FOTA_APP_VERSION 1
#endif

namespace {

constexpr uint64_t kStageBase = fota::config::kStorageStageBaseOffset;

static_assert(kStageBase != 0U, "set [fota.storage] stage_base_offset in config/config.toml");

class TrackerHw {
 public:
  uint32_t NowMs() const { return millis(); }

  bool RadioSend(const uint8_t* packet, uint8_t length) { return lora_.send(LORA_SENDER_ADDRESS, packet, length) >= 0; }

  bool RadioSendDone() {
    bool done = false;
    int16_t rearm = 0;
    (void)lora_.send_done(&done, &rearm);
    if (done) {
      rearm_ok_ = rearm == 0;
    }
    return done;
  }

  bool RadioReceive(uint8_t* packet, uint8_t capacity, uint8_t& length) {
    Address source = 0;
    Address destination = 0;
    return lora_.available() && (lora_.recv(&source, &destination, packet, capacity, &length) >= 0);
  }

  bool RestoreRx() { return rearm_ok_; }
  bool SyncStorage() { return true; }
  void FactoryHeader(fota::HeaderImage& out) const { out.present = false; }
  void SoftwareReset() { _PROTECTED_WRITE(RSTCTRL.SWRR, 1); }

  void WatchdogReset() {
    wdt_enable(WDT_PERIOD_8CLK_gc);
    for (;;) {
    }
  }

  void Log(const char* tag, uint32_t action, uint32_t ticket) {
    char message[16];
    updi_role_log_format_hex(message, action, 2U);
    message[2] = ' ';
    updi_role_log_format_hex(&message[3], ticket, 4U);
    updi_role_log(tag, message);
  }

  bool Start() {
    digitalWriteFast(LORA_PIN_ENABLE, !LORA_POWER_ACTIVE_LEVEL);
    digitalWriteFast(LORA_PIN_GPS_ENABLE, HIGH);
    digitalWriteFast(LORA_PIN_SD_ENABLE, HIGH);
    pinModeFast(LORA_PIN_ENABLE, OUTPUT);
    pinModeFast(LORA_PIN_GPS_ENABLE, OUTPUT);
    pinModeFast(LORA_PIN_SD_ENABLE, OUTPUT);
    pinModeFast(LORA_PIN_SD_DETECT, INPUT);
    pinModeFast(LORA_PIN_RST, INPUT);
    digitalWriteFast(LORA_PIN_SD_CS, HIGH);
    pinModeFast(LORA_PIN_SD_CS, OUTPUT);
    digitalWriteFast(LORA_PIN_ENABLE, LORA_POWER_ACTIVE_LEVEL);
    digitalWriteFast(LORA_PIN_SD_ENABLE, LOW);
    delay(50);
    pinModeFast(LORA_PIN_IRQ, INPUT);
    pinModeFast(LORA_PIN_DIO1, INPUT);
    digitalWriteFast(LORA_PIN_CS, HIGH);
    pinModeFast(LORA_PIN_CS, OUTPUT);
    return SPI.swap(LORA_SPI_ROUTE) &&
           (lora_.init(LORA_RECEIVER_ADDRESS, HELLO_RF_FREQUENCY_MHZ, HELLO_RF_TX_POWER_DBM, HELLO_RF_LONG_RANGE) == 0);
  }

 private:
  LoRa lora_{LORA_PIN_CS, LORA_PIN_IRQ, LORA_PIN_RST, LORA_PIN_DIO1};
  bool rearm_ok_ = true;
};

TrackerHw hardware;
Sd2Card card;
RawStorage storage(card);
fota::ReceiverRunner<TrackerHw, RawStorage> runner(hardware, storage, kStageBase);

}  // namespace

namespace fota_app {

void Initialize() {
  uint8_t key[iw::avr128da28::kHmacKeyBytes];
  const bool ready = hardware.Start() && card.init(SPI_HALF_SPEED, LORA_PIN_SD_CS) &&
                     (iw::avr128da28::ReadHmacKey(key) == iw::avr128da28::ProvisioningResult::kOk) &&
                     (runner.Begin(key) == fota::FotaStatus::kOk);
  memset(key, 0, sizeof key);
  updi_role_log("FOTA_R", ready ? ((FOTA_APP_VERSION == 2) ? "READY V2" : "READY V1") : "INIT_FAILED");
}

void Poll() { runner.Poll(); }

}  // namespace fota_app
