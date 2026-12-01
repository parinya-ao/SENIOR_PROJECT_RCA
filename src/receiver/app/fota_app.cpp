#include "receiver/app/fota_app.h"

#include <avr/wdt.h>
#include <string.h>

#include "avr128da28_nvm.h"
#include "avr128da28_provisioning.h"
#include "avr128da28_rail.h"
#include "board_config.h"
#include "fatfs_file.h"
#include "receiver/app/fota_runner.h"
#include "receiver/app/fota_storage.h"
#include "receiver/app/sd_roundtrip.h"
#include "shared/debug/debug.h"
#include "shared/fota/avr_sdk.h"
#include "shared/fota/periodic_led.h"
#include "shared/fota/transmit_led.h"
#include "shared/fota/zone.h"
// clang-format off: needs the SD library headers avr_sdk.h pulls in.
#include "receiver/app/sd_file_io.h"
// clang-format on
#include "updi_uart.h"

using avr128da28::RampRailOn;
using avr128da28::ReadFlash;
using avr128da28::ReadHmacKey;

namespace {

constexpr uint64_t kStageBase = fota::config::kStorageStageBaseOffset;
RawStorage raw;
fota::FotaStorage<RawStorage> storage(raw);

bool CheckLayout() {
  FATFS volume;
  FIL file;
  fota::HeaderImage golden{};
  UINT got = 0U;
  const bool read =
      fatfs::Mount(volume) == FR_OK &&
      fatfs::Open(file, "GOLDEN.HDR", FA_READ) == FR_OK &&
      f_size(&file) == sizeof golden.bytes &&
      fatfs::Read(file, golden.bytes, sizeof golden.bytes, got) == FR_OK &&
      got == sizeof golden.bytes;
  (void)fatfs::Close(file);
  (void)fatfs::Unmount();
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

#ifdef FOTA_SD_FILE_CHECK
bool CheckSdFile() {
  FATFS volume;
  uint8_t buffer[512];
  if (fatfs::Mount(volume) != FR_OK) return false;
  fota::SdFileIo io;
  const fota::RoundTripResult result =
      fota::RoundTrip(io, buffer, sizeof buffer, 2048U);
  (void)fatfs::Unmount();
  char message[] = "SD_FILE OK 00000000 00000000 00000000";
  if (!result.ok) memcpy(message + 8, "ER", 2U);
  debug::FormatHex(message + 11, result.written, 8U);
  debug::FormatHex(message + 20, result.read, 8U);
  debug::FormatHex(message + 29, result.mismatches, 8U);
  debug::Log("RECEIVER", message);
  return result.ok;
}
#endif

void CheckGolden() {
  uint8_t device_key[avr128da28::kHmacKeyBytes];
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
      ReadHmacKey(device_key) == avr128da28::ProvisioningResult::kOk &&
      fota::DeriveGoldenKey(
          device_key, fota::config::kControlDevice,
          static_cast<uint8_t>(fota::config::kControlKeyVersion),
          key) == fota::FotaStatus::kOk &&
      golden.Authenticate(header, key, crc) == fota::FotaStatus::kOk;
  memset(device_key, 0, sizeof device_key);
  memset(key, 0, sizeof key);
  if (verified) {
    char message[] = "FOTA_GOLDEN_OK 00000000";
    debug::FormatHex(message + sizeof message - 9U, header.image_crc32, 8U);
    debug::Log("RECEIVER", message);
  } else {
    debug::Log("RECEIVER", "FOTA_GOLDEN_FAILED");
  }
}

class TrackerHw {
 public:
  bool FlashRead(uint32_t address, uint8_t* out, uint16_t length) {
    return ReadFlash(address, out, length) == avr128da28::NvmResult::kOk;
  }
  uint32_t NowMs() const { return millis(); }

  bool RadioSend(const uint8_t* packet, uint8_t length) {
    const bool sent = lora_.send(LORA_SENDER_ADDRESS, packet, length) >= 0;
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
      rearm_ok_ = rearm == 0;
      transmit_led_.Done();
      WriteTransmitLed();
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
  void SoftwareReset() {
    // Reset vector 0 is in BOOT, so this restarts into the bootloader.
    debug::Log("APPCODE", "Software restart requested");
    debug::Flush(debug::kFlushAttempts);
    _PROTECTED_WRITE(RSTCTRL.SWRR, 1);
  }

  void WatchdogReset() {
    wdt_enable(WDT_PERIOD_8CLK_gc);
    for (;;) {
    }
  }

  void Log(const char* tag, uint32_t action, uint32_t ticket) {
    const uint32_t start = micros();
    char message[16];
    debug::FormatHex(message, action, 2U);
    message[2] = ' ';
    debug::FormatHex(&message[3], ticket, 4U);
    debug::Log(tag, message);
    const uint32_t elapsed = micros() - start;
    if (elapsed > log_max_us_) log_max_us_ = elapsed;
  }

  void PollTiming(uint32_t elapsed, uint32_t now) {
    if (elapsed > poll_max_us_) poll_max_us_ = elapsed;
    if (now - last_timing_ms_ < 1000U) return;
    char message[] = "FOTA_METRICS 00000000 00000000 0000";
    debug::FormatHex(message + 13, poll_max_us_, 8U);
    message[21] = ' ';
    debug::FormatHex(message + 22, log_max_us_, 8U);
    message[30] = ' ';
    debug::FormatHex(message + 31, debug::Dropped(), 4U);
    debug::Log("RECEIVER", message);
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
    static_assert(LORA_POWER_ACTIVE_LEVEL == 0 && LORA_PIN_ENABLE == PIN_PA7 &&
                      LORA_PIN_SD_ENABLE == PIN_PD6,
                  "rail enables are active-low PA7 and PD6");
    RampRailOn(PORTA, PIN7_bm);
    RampRailOn(PORTD, PIN6_bm);
    delay(50);
    pinModeFast(LORA_PIN_IRQ, INPUT);
    pinModeFast(LORA_PIN_DIO1, INPUT);
    digitalWriteFast(LORA_PIN_CS, HIGH);
    pinModeFast(LORA_PIN_CS, OUTPUT);
    return SPI.swap(LORA_SPI_ROUTE) && (lora_.init(LORA_RECEIVER_ADDRESS) == 0);
  }

 private:
  void WriteTransmitLed() {
    digitalWriteFast(LORA_PIN_LED2, transmit_led_.on() ? LOW : HIGH);
  }

  LoRa lora_{LORA_PIN_CS, LORA_PIN_IRQ, LORA_PIN_RST, LORA_PIN_DIO1};
  bool rearm_ok_ = true;
  fota::TransmitLed transmit_led_;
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
  digitalWriteFast(LORA_PIN_LED2, HIGH);  // active low: off
  pinModeFast(LORA_PIN_LED2, OUTPUT);
  led.Begin(millis());
  debug::Log("APPCODE",
             fota::ZoneEntered(fota::ZoneOfCodeWord(
                 reinterpret_cast<uintptr_t>(&fota_app::Initialize))));
  debug::Log("RECEIVER", "FOTA_BOOT " LORA_BUILD_ID);
  uint8_t key[avr128da28::kHmacKeyBytes];
  uint32_t sectors = 0U;
  ready = hardware.Start() && (sectors = raw.open()) != 0U &&
#ifdef FOTA_SD_FILE_CHECK
          CheckSdFile() &&
#endif
          storage.Open(sectors) && CheckLayout() &&
          (ReadHmacKey(key) == avr128da28::ProvisioningResult::kOk) &&
          (runner.Begin(key) == fota::FotaStatus::kOk);
  memset(key, 0, sizeof key);
  if (ready) {
    char session[] = "FOTA_ACTIVE 00000000";
    debug::FormatHex(session + sizeof session - 9U, runner.installed_session(),
                     8U);
    debug::Log("RECEIVER", session);
  }
  debug::Log("RECEIVER",
             ready ? "FOTA_READY " LORA_BUILD_ID : "FOTA_INIT_FAILED");
  if (ready) debug::Log("APPCODE", "System ready");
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
  debug::Service();
}

}  // namespace fota_app
