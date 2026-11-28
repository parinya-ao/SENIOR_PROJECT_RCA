#include "receiver/fota_app.h"

#include <avr/wdt.h>
#include <string.h>

#include "avr128da28_nvm.h"
#include "avr128da28_provisioning.h"
#include "generated/lora_receiver_board.h"
#include "generated/lora_shared_config.h"
#include "generated/radio_915_config.h"
#include "receiver/fota_led.h"
#include "receiver/fota_runner.h"
#include "receiver/fota_storage.h"
#include "shared/diagnostics/role_log.h"
#include "shared/fota/avr_sdk.h"

namespace {

constexpr uint64_t kStageBase = fota::config::kStorageStageBaseOffset;
Sd2Card card;
RawStorage raw(card);
fota::FotaStorage<RawStorage> storage(raw);

bool CheckLayout() {
  SdVolume volume;
  SdFile root;
  SdFile file;
  fota::HeaderImage golden{};
  if (!volume.init(card, 1U) || !root.openRoot(volume) ||
      !file.open(&root, "GOLDEN.HDR", O_READ))
    return false;
  const bool read = file.fileSize() == sizeof golden.bytes &&
                    file.read(golden.bytes, sizeof golden.bytes) ==
                        static_cast<int16_t>(sizeof golden.bytes);
  file.close();
  root.close();
  fota::SlotStore slots;
  fota::Slot slot{};
  bool present = false;
  return read &&
         slots.Open(fota::config::kControlDevice,
                    static_cast<uint8_t>(fota::config::kControlKeyVersion)) ==
             fota::FotaStatus::kOk &&
         slots.Load(slot, present) == fota::FotaStatus::kOk && present &&
         memcmp(slot.raw_layout.golden_header.bytes, golden.bytes,
                sizeof golden.bytes) == 0;
}

void CheckGolden() {
  uint8_t device_key[iw::avr128da28::kHmacKeyBytes];
  uint8_t key[fota::kKeyBytes];
  fota::HeaderImage image{};
  fota::HeaderPacket header{};
  fota::Staging<decltype(storage)> golden(
      storage, fota::config::kStorageGoldenBaseOffset);
  uint32_t crc = 0U;
  fota::SlotStore slots;
  fota::Slot slot{};
  bool present = false;
  if (slots.Open(fota::config::kControlDevice,
                 static_cast<uint8_t>(fota::config::kControlKeyVersion)) ==
          fota::FotaStatus::kOk &&
      slots.Load(slot, present) == fota::FotaStatus::kOk && present)
    image = slot.raw_layout.golden_header;
  const bool verified =
      image.present &&
      fota::DecodeHeader(image.bytes, sizeof image.bytes, header) ==
          fota::FotaStatus::kOk &&
      iw::avr128da28::ReadHmacKey(device_key) ==
          iw::avr128da28::ProvisioningResult::kOk &&
      fota::DeriveGoldenKey(
          device_key, fota::config::kControlDevice,
          static_cast<uint8_t>(fota::config::kControlKeyVersion),
          key) == fota::FotaStatus::kOk &&
      golden.Authenticate(header, key, crc) == fota::FotaStatus::kOk;
  memset(device_key, 0, sizeof device_key);
  memset(key, 0, sizeof key);
  if (verified) {
    char message[] = "FOTA_GOLDEN_OK 00000000";
    updi_role_log_format_hex(message + sizeof message - 9U, header.image_crc32,
                             8U);
    updi_role_log("RECEIVER", message);
  } else {
    updi_role_log("RECEIVER", "FOTA_GOLDEN_FAILED");
  }
}

class TrackerHw {
 public:
  bool FlashRead(uint32_t address, uint8_t* out, uint16_t length) {
    return iw::avr128da28::ReadFlash(address, out, length) ==
           iw::avr128da28::NvmResult::kOk;
  }
  uint32_t NowMs() const { return millis(); }

  bool RadioSend(const uint8_t* packet, uint8_t length) {
    return lora_.send(LORA_SENDER_ADDRESS, packet, length) >= 0;
  }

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
    return lora_.available() &&
           (lora_.recv(&source, &destination, packet, capacity, &length) >= 0);
  }

  bool RestoreRx() { return rearm_ok_; }
  bool SyncStorage() { return raw.sync(); }
  void SoftwareReset() { _PROTECTED_WRITE(RSTCTRL.SWRR, 1); }

  void WatchdogReset() {
    wdt_enable(WDT_PERIOD_8CLK_gc);
    for (;;) {
    }
  }

  void Log(const char* tag, uint32_t action, uint32_t ticket) {
    const uint32_t start = micros();
    char message[16];
    updi_role_log_format_hex(message, action, 2U);
    message[2] = ' ';
    updi_role_log_format_hex(&message[3], ticket, 4U);
    updi_role_log(tag, message);
    const uint32_t elapsed = micros() - start;
    if (elapsed > log_max_us_) log_max_us_ = elapsed;
  }

  void PollTiming(uint32_t elapsed, uint32_t now) {
    if (elapsed > poll_max_us_) poll_max_us_ = elapsed;
    if (now - last_timing_ms_ < 1000U) return;
    char message[] = "FOTA_METRICS 00000000 00000000 0000";
    updi_role_log_format_hex(message + 13, poll_max_us_, 8U);
    message[21] = ' ';
    updi_role_log_format_hex(message + 22, log_max_us_, 8U);
    message[30] = ' ';
    updi_role_log_format_hex(message + 31, updi_role_log_dropped(), 4U);
    updi_role_log("RECEIVER", message);
    last_timing_ms_ = now;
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
           (lora_.init(LORA_RECEIVER_ADDRESS, HELLO_RF_FREQUENCY_MHZ,
                       HELLO_RF_TX_POWER_DBM, HELLO_RF_LONG_RANGE) == 0);
  }

 private:
  LoRa lora_{LORA_PIN_CS, LORA_PIN_IRQ, LORA_PIN_RST, LORA_PIN_DIO1};
  bool rearm_ok_ = true;
  uint32_t log_max_us_ = 0U;
  uint32_t poll_max_us_ = 0U;
  uint32_t last_timing_ms_ = 0U;
};

TrackerHw hardware;
fota::ReceiverRunner<TrackerHw, decltype(storage)> runner(hardware, storage,
                                                          kStageBase);
bool ready = false;
fota::PeriodicLed led(FOTA_LED_INTERVAL_MS);

}  // namespace

namespace fota_app {

void Initialize() {
  digitalWriteFast(LORA_PIN_LED1, HIGH);
  pinModeFast(LORA_PIN_LED1, OUTPUT);
  led.Begin(millis());
  updi_role_log("RECEIVER", "FOTA_BOOT " LORA_BUILD_ID);
  uint8_t key[iw::avr128da28::kHmacKeyBytes];
  ready = hardware.Start() && card.init(SPI_HALF_SPEED, LORA_PIN_SD_CS) &&
          storage.Open(card.cardSize()) && CheckLayout() &&
          (iw::avr128da28::ReadHmacKey(key) ==
           iw::avr128da28::ProvisioningResult::kOk) &&
          (runner.Begin(key) == fota::FotaStatus::kOk);
  memset(key, 0, sizeof key);
  if (ready) {
    char session[] = "FOTA_ACTIVE 00000000";
    updi_role_log_format_hex(session + sizeof session - 9U,
                             runner.installed_session(), 8U);
    updi_role_log("RECEIVER", session);
  }
  updi_role_log("RECEIVER",
                ready ? "FOTA_READY " LORA_BUILD_ID : "FOTA_INIT_FAILED");
}

void Poll() {
  const uint32_t now = millis();
  if (led.Poll(now)) digitalWriteFast(LORA_PIN_LED1, led.on() ? LOW : HIGH);
  if (ready) {
    if (updi_uart_rx_poll() && updi_uart_rx() == 'G' &&
        runner.context().state == fota::ReceiverState::kIdle) {
      CheckGolden();
    }
    const uint32_t start = micros();
    runner.Poll();
    if (runner.context().state != fota::ReceiverState::kIdle)
      hardware.PollTiming(micros() - start, now);
  }
  updi_role_log_service();
}

}  // namespace fota_app
