#include "receiver/bootloader/fota_boot_app.h"

#include <string.h>

#include "avr128da28_nvm.h"
#include "avr128da28_provisioning.h"
#include "generated/lora_receiver_board.h"
#include "generated/lora_shared_config.h"
#include "generated/radio_915_config.h"
#include "receiver/bootloader/fota_boot_runner.h"
#include "receiver/fota_storage.h"
#include "shared/fota/avr_sdk.h"

namespace {

constexpr uint64_t kStageBase = fota::config::kStorageStageBaseOffset;
constexpr uint64_t kGoldenBase = fota::config::kStorageGoldenBaseOffset;

Sd2Card card;
RawStorage raw(card);
fota::FotaStorage<RawStorage> storage(raw);

class BootHw {
 public:
  bool FlashRead(uint32_t address, uint8_t* out, uint16_t length) {
    return iw::avr128da28::ReadFlash(address, out, length) ==
           iw::avr128da28::NvmResult::kOk;
  }

  bool FlashErase(uint32_t address) {
    return iw::avr128da28::EraseApplicationPage(address) ==
           iw::avr128da28::NvmResult::kOk;
  }

  bool FlashWrite(uint32_t address, const uint8_t* page) {
    const iw::avr128da28::NvmResult result =
        iw::avr128da28::ProgramApplicationPage(address, page);
    return (result == iw::avr128da28::NvmResult::kOk) ||
           (result == iw::avr128da28::NvmResult::kUnchanged);
  }

  bool OpenStorage(const fota::RawLayout& layout) {
    if (storage_ready_) return true;
    digitalWriteFast(LORA_PIN_CS, HIGH);
    pinModeFast(LORA_PIN_CS, OUTPUT);
    digitalWriteFast(LORA_PIN_SD_CS, HIGH);
    pinModeFast(LORA_PIN_SD_CS, OUTPUT);
    digitalWriteFast(LORA_PIN_SD_ENABLE, HIGH);
    pinModeFast(LORA_PIN_SD_ENABLE, OUTPUT);
    digitalWriteFast(LORA_PIN_SD_ENABLE, LOW);
    delay(50);
    storage_ready_ = SPI.swap(LORA_SPI_ROUTE) &&
                     card.init(SPI_HALF_SPEED, LORA_PIN_SD_CS) &&
                     storage.OpenRaw(layout, card.cardSize());
    return storage_ready_;
  }

  void JumpToApplication(uint32_t address) {
    cli();
    _PROTECTED_WRITE(CPUINT.CTRLA, 0);
    if (address == fota::config::kAppStart) {
      asm volatile("jmp %0" : : "n"(fota::config::kAppStart));
    }
    HoldForUpdi();
  }

  void HoldForUpdi() {
    for (;;) {
    }
  }

  void Log(const char*, uint32_t, uint32_t) {}

 private:
  bool storage_ready_ = false;
};

BootHw hardware;
fota::BootRunner<BootHw, decltype(storage)> runner(hardware, storage,
                                                   kStageBase, kGoldenBase);

}  // namespace

namespace fota_boot_app {

void Initialize() {
  uint8_t key[iw::avr128da28::kHmacKeyBytes];
  const bool ready = iw::avr128da28::ReadHmacKey(key) ==
                         iw::avr128da28::ProvisioningResult::kOk &&
                     runner.Begin(key) == fota::FotaStatus::kOk;
  memset(key, 0, sizeof key);
  if (!ready) {
    hardware.HoldForUpdi();
  }
}

void Poll() { runner.Poll(); }

}  // namespace fota_boot_app
