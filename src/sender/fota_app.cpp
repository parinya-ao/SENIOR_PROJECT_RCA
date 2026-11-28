#include "sender/fota_app.h"

#include <string.h>

#include "avr128da28_nvm.h"
#include "avr128da28_provisioning.h"
#include "fota_v2_image.h"
#include "generated/lora_sender_board.h"
#include "generated/lora_shared_config.h"
#include "generated/radio_915_config.h"
#include "sender/fota_runner.h"
#include "shared/diagnostics/role_log.h"
#include "shared/fota/avr_sdk.h"

namespace {

class GatewayHw {
 public:
  uint32_t NowMs() const { return millis(); }

  bool RadioSend(const uint8_t* packet, uint8_t length) {
    return lora_.send(LORA_RECEIVER_ADDRESS, packet, length) >= 0;
  }

  bool RadioSendDone() {
    bool done = false;
    int16_t rearm = 0;
    (void)lora_.send_done(&done, &rearm);
    return done;
  }

  bool RadioReceive(uint8_t* packet, uint8_t capacity, uint8_t& length) {
    Address source = 0;
    Address destination = 0;
    return lora_.available() &&
           (lora_.recv(&source, &destination, packet, capacity, &length) >= 0);
  }

  uint32_t ImageSize() const { return kFotaImageSize; }
  uint32_t FirmwareVersion() const { return kFotaImageVersion; }

  bool ReadImage(uint32_t offset, uint8_t* out, uint16_t length) const {
    return offset <= kFotaImageSize && length <= kFotaImageSize - offset &&
           (iw::avr128da28::ReadFlash(fota::config::kImageFlashAddress + offset,
                                      out, length) ==
            iw::avr128da28::NvmResult::kOk);
  }

  void Log(const char* tag, uint32_t action, uint32_t ticket) {
    if (action == static_cast<uint32_t>(fota::ActionKind::kFirstInstall)) {
      updi_role_log("GATEWAY", "FOTA_INSTALL_REQUEST");
    }
    char message[16];
    updi_role_log_format_hex(message, action, 2U);
    message[2] = ' ';
    updi_role_log_format_hex(&message[3], ticket, 4U);
    updi_role_log(tag, message);
  }

  bool Start() {
    pinModeFast(LORA_PIN_IRQ, INPUT);
    pinModeFast(LORA_PIN_DIO1, INPUT);
    digitalWriteFast(LORA_PIN_CS, HIGH);
    pinModeFast(LORA_PIN_CS, OUTPUT);
    return SPI.swap(LORA_SPI_ROUTE) &&
           (lora_.init(LORA_SENDER_ADDRESS, HELLO_RF_FREQUENCY_MHZ,
                       HELLO_RF_TX_POWER_DBM, HELLO_RF_LONG_RANGE) == 0);
  }

 private:
  LoRa lora_{LORA_PIN_CS, LORA_PIN_IRQ, LORA_PIN_RST, LORA_PIN_DIO1};
};

GatewayHw hardware;
fota::SenderRunner<GatewayHw> runner(hardware);
bool ready = false;
bool started = false;
bool running = false;

void LogSession(const char* tag, uint32_t session) {
  char encoded[9];
  updi_role_log_format_hex(encoded, session, 8U);
  char message[32];
  snprintf(message, sizeof message, "%s %s", tag, encoded);
  updi_role_log("GATEWAY", message);
}

}  // namespace

namespace fota_app {

void Initialize() {
  uint8_t key[iw::avr128da28::kHmacKeyBytes];
  ready = hardware.Start() &&
          (iw::avr128da28::ReadHmacKey(key) ==
           iw::avr128da28::ProvisioningResult::kOk) &&
          (runner.Begin(key) == fota::FotaStatus::kOk) &&
          runner.context().state == fota::SenderState::kIdle;
  memset(key, 0, sizeof key);
}

void Poll() {
  if (updi_uart_rx_poll()) {
    const uint8_t command = updi_uart_rx();
    if (command == '?') {
      updi_role_log("GATEWAY", ready && !started ? "FOTA_READY " LORA_BUILD_ID
                                                 : "FOTA_BLOCKED");
    } else if (command == 'F' && ready && !started) {
      started = true;
      running = runner.StartUpdate() == fota::FotaStatus::kOk;
      LogSession(running ? "FOTA_START" : "FOTA_FAILED",
                 runner.context().session);
    }
  }
  if (running) {
    runner.Poll();
    if (runner.confirmed() ||
        runner.context().state == fota::SenderState::kError) {
      LogSession(runner.confirmed() ? "FOTA_SUCCESS" : "FOTA_FAILED",
                 runner.context().session);
      running = false;
    }
  }
  updi_role_log_service();
}

}  // namespace fota_app
