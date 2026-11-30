#include "sender/fota_app.h"

#include <string.h>

#include "avr128da28_nvm.h"
#include "avr128da28_provisioning.h"
#include "board_config.h"
#include "sender/fota_uart.h"
#include "sender/gateway_leds.h"
#include "sender/updi_block.h"
#include "shared/debug/debug.h"
#include "shared/fota/avr_sdk.h"
#include "updi_uart.h"

using avr128da28::ReadHmacKey;

namespace {

// Block-mode mailbox (see updi_block.h). Used only after the host enables it.
fota::UpdiBlock mailbox;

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
  int Get() const {
    const int block_byte = mailbox.Get();
    if (block_byte >= 0) return block_byte;
    return updi_uart_rx_poll() ? updi_uart_rx() : -1;
  }

  bool Send(const char* line) const {
    const uint32_t started = NowMs();
    mailbox.Restart();  // drop a partial line left by a failed send
    // Resynchronize after any partial legacy debug record.
    bool sent = SendByte('\n', started);
    for (; sent && *line != '\0'; ++line)
      sent = SendByte(static_cast<uint8_t>(*line), started);
    return sent;
  }

 private:
  bool SendByte(uint8_t byte, uint32_t started) const {
    while (Connected() && NowMs() - started < kOutputWaitMs) {
      if (mailbox.Active() ? mailbox.PutByte(byte) : updi_uart_try_tx(byte))
        return true;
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
    const bool sent = lora_.send(LORA_RECEIVER_ADDRESS, packet, length) >= 0;
    if (sent) {
      transmit_led_.Started();
      WriteTransmitLed();
    }
    return sent;
  }

  bool RadioSendDone() {
    bool done = false;
    int16_t rearm = 0;
    (void)lora_.send_done(&done, &rearm);
    if (done) {
      transmit_led_.Done();
      WriteTransmitLed();
    }
    return done;
  }

  /// Non-blocking: toggles LED1 once per heartbeat deadline.
  void PollHeartbeat() {
    if (heartbeat_.Poll(millis())) WriteHeartbeat();
  }

  bool RadioReceive(uint8_t* packet, uint8_t capacity, uint8_t& length) {
    Address source = 0;
    Address destination = 0;
    return lora_.available() &&
           (lora_.recv(&source, &destination, packet, capacity, &length) >= 0);
  }

  uint32_t ImageSize() const { return uart_image.size(); }
  uint32_t FirmwareVersion() const { return uart_image.version(); }

  bool ReadImage(uint32_t offset, uint8_t* out, uint16_t length) const {
    return uart_image.Read(offset, out, length);
  }

  void Log(const char*, uint32_t, uint32_t) {}

  bool Start() {
    pinModeFast(LORA_PIN_IRQ, INPUT);
    pinModeFast(LORA_PIN_DIO1, INPUT);
    digitalWriteFast(LORA_PIN_CS, HIGH);
    pinModeFast(LORA_PIN_CS, OUTPUT);
    digitalWriteFast(LORA_PIN_LED1, HIGH);  // active low: off
    digitalWriteFast(LORA_PIN_LED2, HIGH);
    pinModeFast(LORA_PIN_LED1, OUTPUT);
    pinModeFast(LORA_PIN_LED2, OUTPUT);
    heartbeat_.Begin(millis());
    return SPI.swap(LORA_SPI_ROUTE) && (lora_.init(LORA_SENDER_ADDRESS) == 0);
  }

 private:
  void WriteHeartbeat() {
    digitalWriteFast(LORA_PIN_LED1, heartbeat_.on() ? LOW : HIGH);
  }
  void WriteTransmitLed() {
    digitalWriteFast(LORA_PIN_LED2, transmit_led_.on() ? LOW : HIGH);
  }

  LoRa lora_{LORA_PIN_CS, LORA_PIN_IRQ, LORA_PIN_RST, LORA_PIN_DIO1};
  fota::PeriodicLed heartbeat_{fota::kHeartbeatMs};
  fota::TransmitLed transmit_led_;
};

GatewayHw hardware;
fota::SenderRunner<GatewayHw> runner(hardware);
fota::SenderUart<GatewayUartIo, GatewayHw> uart(uart_io, uart_image, runner);

}  // namespace

namespace fota_app {

void Initialize() {
  // Publish the mailbox address for the UPDI host; zero means no mailbox.
  mailbox.Init();
  const uintptr_t address = reinterpret_cast<uintptr_t>(&mailbox.mailbox());
  GPR_GPR0 = static_cast<uint8_t>(address & 0xFFU);
  GPR_GPR1 = static_cast<uint8_t>(address >> 8U);
  uint8_t key[avr128da28::kHmacKeyBytes];
  const bool opened =
      hardware.Start() &&
      (ReadHmacKey(key) == avr128da28::ProvisioningResult::kOk) &&
      (runner.Open(key) == fota::FotaStatus::kOk);
  const bool identified = uart_io.Identify();
  uart.Ready(opened && identified);
  memset(key, 0, sizeof key);
}

void Poll() {
  const int command = uart_io.Get();
  if (command >= 0) (void)uart.Feed(command, false);
  uart.Poll();
  hardware.PollHeartbeat();
  debug::Service();
}

}  // namespace fota_app
