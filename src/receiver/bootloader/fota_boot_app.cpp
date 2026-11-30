#include "receiver/bootloader/fota_boot_app.h"

#include <string.h>

#include "avr128da28_nvm.h"
#include "avr128da28_provisioning.h"
#include "avr128da28_rail.h"
#include "board_config.h"
#include "receiver/app/fota_storage.h"
#include "receiver/bootloader/fota_boot_runner.h"
#include "shared/debug/debug.h"
#include "shared/fota/avr_sdk.h"
#include "shared/fota/zone.h"

using avr128da28::EraseApplicationPage;
using avr128da28::ProgramApplicationPage;
using avr128da28::RampRailOn;
using avr128da28::ReadFlash;
using avr128da28::ReadHmacKey;

namespace {

constexpr uint64_t kStageBase = fota::config::kStorageStageBaseOffset;
constexpr uint64_t kGoldenBase = fota::config::kStorageGoldenBaseOffset;

Sd2Card card;
RawStorage raw(card);
fota::FotaStorage<RawStorage> storage(raw);

class BootHw {
 public:
  bool FlashRead(uint32_t address, uint8_t* out, uint16_t length) {
    return ReadFlash(address, out, length) == avr128da28::NvmResult::kOk;
  }

  bool FlashErase(uint32_t address) {
    return EraseApplicationPage(address) == avr128da28::NvmResult::kOk;
  }

  bool FlashWrite(uint32_t address, const uint8_t* page) {
    const avr128da28::NvmResult result = ProgramApplicationPage(address, page);
    return (result == avr128da28::NvmResult::kOk) ||
           (result == avr128da28::NvmResult::kUnchanged);
  }

  bool OpenStorage(const fota::RawLayout& layout) {
    if (storage_ready_) return true;
    digitalWriteFast(LORA_PIN_CS, HIGH);
    pinModeFast(LORA_PIN_CS, OUTPUT);
    digitalWriteFast(LORA_PIN_SD_CS, HIGH);
    pinModeFast(LORA_PIN_SD_CS, OUTPUT);
    static_assert(LORA_POWER_ACTIVE_LEVEL == 0 && LORA_PIN_SD_ENABLE == PIN_PD6,
                  "the SD rail enable is active-low PD6");
    RampRailOn(PORTD, PIN6_bm);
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

  // Flushed at once: the next step may be a jump that leaves this image.
  void Notice(const char* message) {
    debug::Log("BOOTLOADER", message);
    debug::Flush(debug::kFlushAttempts);
  }

 private:
  bool storage_ready_ = false;
};

BootHw hardware;
fota::BootRunner<BootHw, decltype(storage)> runner(hardware, storage,
                                                   kStageBase, kGoldenBase);

}  // namespace

namespace fota_boot_app {

void Initialize() {
  hardware.Notice(fota::ZoneEntered(fota::ZoneOfCodeWord(
      reinterpret_cast<uintptr_t>(&fota_boot_app::Initialize))));
  uint8_t key[avr128da28::kHmacKeyBytes];
  const bool ready = ReadHmacKey(key) == avr128da28::ProvisioningResult::kOk &&
                     runner.Begin(key) == fota::FotaStatus::kOk;
  memset(key, 0, sizeof key);
  if (!ready) {
    hardware.HoldForUpdi();
  }
}

void Poll() { runner.Poll(); }

}  // namespace fota_boot_app
