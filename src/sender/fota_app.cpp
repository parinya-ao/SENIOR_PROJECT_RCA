#include "sender/fota_app.h"

#include <string.h>

#include "avr128da28_nvm.h"
#include "avr128da28_provisioning.h"
#include "board_config.h"
#include "firmware_image.h"
#include "sender/fota_uart.h"
#include "shared/debug/debug.h"
#include "shared/fota/avr_sdk.h"
#include "updi_uart.h"

using avr128da28::ReadFlash;
using avr128da28::ReadHmacKey;

namespace {

class GatewayUartIo {
 public:
  bool Identify() {
    uint8_t serial[avr128da28::kDeviceUidBytes];
    if (avr128da28::ReadDeviceUid(serial) !=
        avr128da28::ProvisioningResult::kOk)
      return false;
    for (uint8_t i = 0U; i < sizeof serial; ++i)
      debug::FormatHex(&serial_[2U * i], serial[i], 2U);
    return true;
  }

  const char* Identity() const { return serial_; }
  uint32_t NowMs() const { return millis(); }
  bool Connected() const { return updi_uart_enabled(); }
  int Get() const { return updi_uart_rx_poll() ? updi_uart_rx() : -1; }

  bool Send(const char* line) const {
    const uint32_t started = NowMs();
    // Resynchronize after any partial legacy debug record.
    if (!SendByte('\n', started)) return false;
    for (; *line != '\0'; ++line)
      if (!SendByte(static_cast<uint8_t>(*line), started)) return false;
    return true;
  }

 private:
  bool SendByte(uint8_t byte, uint32_t started) const {
    while (Connected() && NowMs() - started < kOutputWaitMs) {
      if (updi_uart_try_tx(byte)) return true;
    }
    return false;
  }

  static constexpr uint32_t kOutputWaitMs = 2000U;
  char serial_[2U * avr128da28::kDeviceUidBytes + 1U]{};
};

GatewayUartIo uart_io;
fota::UartImage<GatewayUartIo> uart_image(uart_io);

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

  uint32_t ImageSize() const {
    return uart_image.size() != 0U ? uart_image.size() : kFotaImageSize;
  }
  uint32_t FirmwareVersion() const {
    return uart_image.size() != 0U ? uart_image.version() : kFotaImageVersion;
  }

  bool ReadImage(uint32_t offset, uint8_t* out, uint16_t length) const {
    if (uart_image.size() != 0U) return uart_image.Read(offset, out, length);
    return offset <= kFotaImageSize && length <= kFotaImageSize - offset &&
           (ReadFlash(fota::config::kImageFlashAddress + offset, out, length) ==
            avr128da28::NvmResult::kOk);
  }

  void Log(const char* tag, uint32_t action, uint32_t ticket) {
    if (uart_image.size() != 0U) return;
    if (action == static_cast<uint32_t>(fota::ActionKind::kFirstInstall)) {
      debug::Log("GATEWAY", "FOTA_INSTALL_REQUEST");
    }
    char message[16];
    debug::FormatHex(message, action, 2U);
    message[2] = ' ';
    debug::FormatHex(&message[3], ticket, 4U);
    debug::Log(tag, message);
  }

  bool Start() {
    pinModeFast(LORA_PIN_IRQ, INPUT);
    pinModeFast(LORA_PIN_DIO1, INPUT);
    digitalWriteFast(LORA_PIN_CS, HIGH);
    pinModeFast(LORA_PIN_CS, OUTPUT);
    return SPI.swap(LORA_SPI_ROUTE) && (lora_.init(LORA_SENDER_ADDRESS) == 0);
  }

 private:
  LoRa lora_{LORA_PIN_CS, LORA_PIN_IRQ, LORA_PIN_RST, LORA_PIN_DIO1};
};

GatewayHw hardware;
fota::SenderRunner<GatewayHw> runner(hardware);
fota::SenderUart<GatewayUartIo, GatewayHw> uart(uart_io, uart_image, runner);
bool ready = false;
bool started = false;
bool running = false;

void LogSession(const char* tag, uint32_t session) {
  char encoded[9];
  debug::FormatHex(encoded, session, 8U);
  char message[32];
  char* out = fota::AppendText(message, tag);
  *out++ = ' ';
  *fota::AppendText(out, encoded) = '\0';
  debug::Log("GATEWAY", message);
}

}  // namespace

namespace fota_app {

void Initialize() {
  uint8_t key[avr128da28::kHmacKeyBytes];
  const bool opened =
      hardware.Start() &&
      (ReadHmacKey(key) == avr128da28::ProvisioningResult::kOk) &&
      (runner.Open(key) == fota::FotaStatus::kOk);
  const bool identified = uart_io.Identify();
  uart.Ready(opened && identified);
  ready = opened && runner.PrepareEmbedded() == fota::FotaStatus::kOk &&
          runner.context().state == fota::SenderState::kIdle;
  memset(key, 0, sizeof key);
}

void Poll() {
  const int command = uart_io.Get();
  if (command >= 0 && !uart.Feed(command, running) && !uart.claimed()) {
    if (command == '?') {
      debug::Log("GATEWAY", ready && !started ? "FOTA_READY " LORA_BUILD_ID
                                              : "FOTA_BLOCKED");
    } else if (command == 'F' && ready && !started) {
      started = true;
      running = runner.StartUpdate() == fota::FotaStatus::kOk;
      LogSession(running ? "FOTA_START" : "FOTA_FAILED",
                 runner.context().session);
    }
  }
  uart.Poll();
  if (running) {
    runner.Poll();
    if (runner.confirmed() ||
        runner.context().state == fota::SenderState::kError) {
      LogSession(runner.confirmed() ? "FOTA_SUCCESS" : "FOTA_FAILED",
                 runner.context().session);
      running = false;
    }
  }
  debug::Service();
}

}  // namespace fota_app
