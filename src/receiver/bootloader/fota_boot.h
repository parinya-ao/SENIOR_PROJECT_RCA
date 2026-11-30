#ifndef FOTA_RECEIVER_BOOTLOADER_FOTA_BOOT_H_
#define FOTA_RECEIVER_BOOTLOADER_FOTA_BOOT_H_

#include <stdint.h>

#include "shared/fota/model.h"

namespace fota {

enum class BootState : uint8_t {
  kCheck,
  kInstall,
  kRecovery,
  kRunApp,
  kWaitUpdi,
  kStopped
};
enum class BootImage : uint8_t { kNone, kActive, kTarget, kGolden };
enum class BootEventKind : uint8_t { kInit, kReset, kOpDone, kHandoffReady };

struct BootEvent {
  BootEventKind kind = BootEventKind::kInit;
  uint32_t ticket = kNoTicket;
  bool ok = false;
  BootImage image = BootImage::kNone;
  uint32_t start = 0U;
  uint32_t size = 0U;
  bool retryable = false;
  bool claimed = false;
  bool metadata_unreadable = false;
};

struct BootContext {
  BootState state;
  BootImage image;
  uint32_t start;
  uint32_t pages;
  uint32_t page;
  uint32_t retries_left;
  ActionKind operation;
  uint32_t ticket;
  bool claimed;
  bool verified;
};

[[nodiscard]] BootContext MakeBootContext();
[[nodiscard]] FotaStatus StepBoot(BootContext& context, const BootEvent& event,
                                  ActionList& actions);

}  // namespace fota

#endif
