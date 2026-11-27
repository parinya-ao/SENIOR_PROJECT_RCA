#include <Arduino.h>
#include <SD.h>
#include <SPI.h>
#include <raw-storage.h>
#include <string.h>

#include "avr128da28_nvm.h"
#include "avr128da28_provisioning.h"
#include "receiver/bootloader/fota_boot_app.h"
#include "generated/lora_receiver_board.h"
#include "receiver/bootloader/fota_boot_runner.h"

namespace {

constexpr uint64_t kStageBase = fota::config::kStorageStageBaseOffset;
constexpr uint64_t kGoldenBase = fota::config::kStorageGoldenBaseOffset;

static_assert(kStageBase != 0U && kGoldenBase != 0U, "set [fota.storage] offsets in config/config.toml");

class BootHw {
 public:
  bool FlashRead(uint32_t address, uint8_t* out, uint16_t length) {
    return iw::avr128da28::ReadFlash(address, out, length) == iw::avr128da28::NvmResult::kOk;
  }

  bool FlashErase(uint32_t) { return true; }

  bool FlashWrite(uint32_t address, const uint8_t* page) {
    const iw::avr128da28::NvmResult result = iw::avr128da28::ProgramPageIfChanged(address, page);
    return (result == iw::avr128da28::NvmResult::kOk) || (result == iw::avr128da28::NvmResult::kUnchanged);
  }

  void FactoryHeader(fota::HeaderImage& out) const { out.present = false; }
  void GoldenHeader(fota::HeaderImage& out) const { out.present = false; }

  void JumpToApplication(uint32_t address) {
    cli();
    _PROTECTED_WRITE(CPUINT.CTRLA, 0);
    if (address == 0x4000U) {
      asm volatile("jmp 0x4000");
    }
  }

  void HoldForUpdi() {
    for (;;) {
    }
  }

  void Log(const char*, uint32_t, uint32_t) {}
};

BootHw hardware;
Sd2Card card;
RawStorage storage(card);
fota::BootRunner<BootHw, RawStorage> runner(hardware, storage, kStageBase, kGoldenBase);

}  // namespace

namespace fota_boot_app {

void Initialize() {
  uint8_t key[iw::avr128da28::kHmacKeyBytes];
  digitalWriteFast(LORA_PIN_SD_CS, HIGH);
  pinModeFast(LORA_PIN_SD_CS, OUTPUT);
  pinModeFast(LORA_PIN_SD_ENABLE, OUTPUT);
  digitalWriteFast(LORA_PIN_SD_ENABLE, LOW);
  delay(50);
  const bool ready = card.init(SPI_HALF_SPEED, LORA_PIN_SD_CS) &&
                     (iw::avr128da28::ReadHmacKey(key) == iw::avr128da28::ProvisioningResult::kOk) &&
                     (runner.Begin(key) == fota::FotaStatus::kOk);
  memset(key, 0, sizeof key);
  if (!ready) {
    hardware.HoldForUpdi();
  }
}

void Poll() { runner.Poll(); }

}  // namespace fota_boot_app
