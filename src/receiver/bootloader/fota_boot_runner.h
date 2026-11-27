#ifndef FOTA_RECEIVER_BOOTLOADER_FOTA_BOOT_RUNNER_H_
#define FOTA_RECEIVER_BOOTLOADER_FOTA_BOOT_RUNNER_H_

#include <string.h>

#include "receiver/bootloader/fota_boot.h"
#include "receiver/staging.h"
#include "shared/fota/slot_record.h"

namespace fota {

inline constexpr uint8_t kBootQueueDepth = 2U;
inline constexpr uint8_t kBootPassBound = 64U;
inline constexpr uint16_t kBootStepBound = 4096U;

inline constexpr uint64_t kBootFlashWindow = 1ULL << 40U;

template <typename Hw, typename Storage>
class BootMedia {
 public:
  BootMedia(Hw& hw, Storage& storage) : hw_(hw), storage_(storage) {}

  bool read(uint64_t offset, uint8_t* data, uint16_t length) {
    if (offset >= kBootFlashWindow) {
      return hw_.FlashRead(static_cast<uint32_t>(config::kAppStart +
                                                 (offset - kBootFlashWindow)),
                           data, length);
    }
    return storage_.read(offset, data, length);
  }

  bool write(uint64_t, const uint8_t*, uint16_t) { return false; }

 private:
  Hw& hw_;
  Storage& storage_;
};

template <typename Hw, typename Storage>
class BootRunner {
 public:
  BootRunner(Hw& hw, Storage& storage, uint64_t stage_base,
             uint64_t golden_base)
      : hw_(hw),
        media_(hw, storage),
        flash_(media_, kBootFlashWindow),
        staged_(media_, stage_base),
        golden_(media_, golden_base) {}

  [[nodiscard]] FotaStatus Begin(const uint8_t* device_key) {
    if (device_key == nullptr) {
      return FotaStatus::kInvalidArgument;
    }
    memcpy(device_key_, device_key, kKeyBytes);
    context_ = MakeBootContext();
    const auto key_version = static_cast<uint8_t>(config::kControlKeyVersion);
    if ((slots_.Open(config::kControlDevice, key_version) != FotaStatus::kOk) ||
        (DeriveGoldenKey(device_key_, config::kControlDevice, key_version,
                         golden_key_) != FotaStatus::kOk)) {
      return FotaStatus::kInvalidState;
    }
    BootEvent event{};
    event.kind = BootEventKind::kReset;
    Enqueue(event);
    return FotaStatus::kOk;
  }

  void Poll() {
    for (uint16_t step = 0U; (step < kBootStepBound) && (queue_count_ != 0U) &&
                             (context_.state != BootState::kStopped) &&
                             (context_.state != BootState::kWaitUpdi);
         ++step) {
      const BootEvent event = queue_[queue_head_];
      queue_head_ = static_cast<uint8_t>((queue_head_ + 1U) % kBootQueueDepth);
      --queue_count_;
      ActionList actions{};
      if (StepBoot(context_, event, actions) != FotaStatus::kOk) {
        continue;
      }
      for (uint8_t index = 0U; index < actions.count; ++index) {
        Execute(actions.items[index]);
      }
    }
  }

  [[nodiscard]] const BootContext& context() const { return context_; }

 private:
  void Enqueue(const BootEvent& event) {
    if (queue_count_ < kBootQueueDepth) {
      queue_[(queue_head_ + queue_count_) % kBootQueueDepth] = event;
      ++queue_count_;
    }
  }

  void Done(uint32_t ticket, bool ok, bool retryable,
            bool metadata_unreadable = false) {
    BootEvent event{};
    event.kind = BootEventKind::kOpDone;
    event.ticket = ticket;
    event.ok = ok;
    event.retryable = retryable;
    event.image = image_;
    event.start = config::kAppStart;
    event.size = header_.firmware_size;
    event.claimed = claimed_;
    event.metadata_unreadable = metadata_unreadable;
    Enqueue(event);
  }

  bool Decode(const HeaderImage& image) {
    image_header_ = image;
    return image.present && (DecodeHeader(image.bytes, config::kHeaderSize,
                                          header_) == FotaStatus::kOk);
  }

  void Inspect(uint32_t ticket) {
    BootChoice choice{};
    HeaderImage factory{};
    const bool readable = slots_.Inspect(choice) == FotaStatus::kOk;
    factory_ = readable && choice.empty;
    if (factory_) {
      hw_.FactoryHeader(factory);
      choice.image = BootImageChoice::kActive;
      choice.header = factory;
    }
    const bool ok = readable && Decode(choice.header) &&
                    (!factory_ || header_.firmware_version == 1U);
    image_ = (choice.image == BootImageChoice::kTarget) ? BootImage::kTarget
                                                        : BootImage::kActive;
    golden_active_ = choice.active_golden;
    claimed_ = choice.claimed;
    Done(ticket, ok, false, !readable);
  }

  bool AuthenticateFlash() {
    uint32_t crc = 0U;
    return image_header_.present &&
           (flash_.Authenticate(header_,
                                golden_active_ ? golden_key_ : device_key_,
                                crc) == FotaStatus::kOk);
  }

  bool AuthenticateStaged() {
    Slot slot{};
    bool present = false;
    uint32_t crc = 0U;
    return (slots_.Load(slot, present) == FotaStatus::kOk) && present &&
           slot.candidate.present &&
           (memcmp(slot.candidate.bytes, image_header_.bytes,
                   config::kHeaderSize) == 0) &&
           (slot.pages_done == PageCount(header_.firmware_size)) &&
           (staged_.Authenticate(header_, device_key_, crc) ==
            FotaStatus::kOk) &&
           (crc == slot.staged_crc);
  }

  bool AuthenticateGolden(uint32_t ticket) {
    HeaderImage golden{};
    uint32_t crc = 0U;
    hw_.GoldenHeader(golden);
    const bool ok =
        Decode(golden) &&
        (golden_.Authenticate(header_, golden_key_, crc) == FotaStatus::kOk);
    image_ = BootImage::kGolden;
    golden_active_ = true;
    factory_ = false;
    Done(ticket, ok, false);
    return ok;
  }

  bool CheckActiveFlash() {
    Slot slot{};
    bool present = false;
    if (slots_.Load(slot, present) != FotaStatus::kOk || !present) return false;
    image_ = BootImage::kActive;
    golden_active_ = slot.active_golden;
    failed_ = true;
    return Decode(slot.active) && AuthenticateFlash();
  }

  bool PageSource(uint32_t address, uint8_t* page) {
    uint32_t checked = 0U;
    if (PageAddress(config::kAppStart, PageCount(header_.firmware_size),
                    (address - config::kAppStart) / config::kPageSizeBytes,
                    checked) != FotaStatus::kOk ||
        checked != address) {
      return false;
    }
    const uint32_t index =
        (address - config::kAppStart) / config::kPageSizeBytes;
    if (image_ == BootImage::kTarget) {
      Slot slot{};
      bool present = false;
      if ((slots_.Load(slot, present) != FotaStatus::kOk) || !present ||
          !slot.claimed || (slot.kind != SlotKind::kInstall)) {
        return false;
      }
      return staged_.ReadPage(index, page) == FotaStatus::kOk;
    }
    return golden_.ReadPage(index, page) == FotaStatus::kOk;
  }

  void FlashStep(const Action& action) {
    uint8_t page[config::kPageSizeBytes];
    bool ok = action.arg0 >= config::kAppStart;
    ok = ok && PageSource(action.arg0, page);
    if (ok && (action.kind == ActionKind::kFlashErase)) {
      ok = hw_.FlashErase(action.arg0);
    } else if (ok && (action.kind == ActionKind::kFlashWrite)) {
      ok = hw_.FlashWrite(action.arg0, page);
    } else if (ok) {
      uint8_t back[config::kPageSizeBytes];
      ok = hw_.FlashRead(action.arg0, back, config::kPageSizeBytes) &&
           (memcmp(back, page, sizeof back) == 0);
    }
    Done(action.ticket, ok, ok ? false : true);
  }

  void Execute(const Action& action) {
    if (config::kDebugEnabled) {
      hw_.Log("B", static_cast<uint32_t>(action.kind), action.ticket);
    }
    const ActionKind kind = action.kind;
    if (kind == ActionKind::kInspectMetadata) {
      Inspect(action.ticket);
    } else if (kind == ActionKind::kAuthenticateFlash) {
      Done(action.ticket, AuthenticateFlash(), false);
    } else if (kind == ActionKind::kAuthenticateStaged) {
      Done(action.ticket, AuthenticateStaged(), false);
    } else if (kind == ActionKind::kAuthenticateGolden) {
      (void)AuthenticateGolden(action.ticket);
    } else if (kind == ActionKind::kCheckActiveFlash) {
      Done(action.ticket, CheckActiveFlash(), false);
    } else if (kind == ActionKind::kCheckGoldenFlash) {
      HeaderImage golden{};
      hw_.GoldenHeader(golden);
      image_ = BootImage::kGolden;
      golden_active_ = true;
      Done(action.ticket, Decode(golden) && AuthenticateFlash(), false);
    } else if (kind == ActionKind::kClaimWrite) {
      Done(action.ticket, slots_.Claim() == FotaStatus::kOk, false);
    } else if (kind == ActionKind::kClaimReadback) {
      BootChoice choice{};
      Done(action.ticket,
           (slots_.Inspect(choice) == FotaStatus::kOk) && choice.claimed,
           false);
    } else if ((kind == ActionKind::kFlashErase) ||
               (kind == ActionKind::kFlashWrite) ||
               (kind == ActionKind::kFlashReadback)) {
      FlashStep(action);
    } else {
      ExecuteFinish(action);
    }
  }

  void ExecuteFinish(const Action& action) {
    const ActionKind kind = action.kind;
    if (kind == ActionKind::kFinalizeWrite) {
      Done(action.ticket,
           slots_.Finalize(image_header_, golden_active_, failed_) ==
               FotaStatus::kOk,
           true);
    } else if (kind == ActionKind::kFinalizeReadback) {
      BootChoice choice{};
      Done(action.ticket,
           (slots_.Inspect(choice) == FotaStatus::kOk) &&
               (choice.image == BootImageChoice::kActive) &&
               choice.active_golden == golden_active_ &&
               (memcmp(choice.header.bytes, image_header_.bytes,
                       config::kHeaderSize) == 0),
           true);
    } else if (kind == ActionKind::kPrepareHandoff) {
      if (AuthenticateFlash() &&
          (!factory_ ||
           slots_.Finalize(image_header_, false) == FotaStatus::kOk)) {
        BootEvent event{};
        event.kind = BootEventKind::kHandoffReady;
        event.ticket = action.ticket;
        Enqueue(event);
      } else {
        Done(action.ticket, false, false);
      }
    } else if (kind == ActionKind::kJumpApp) {
      hw_.JumpToApplication(action.arg0);
    } else if (kind == ActionKind::kHoldUpdi) {
      hw_.HoldForUpdi();
    }
  }

  Hw& hw_;
  BootMedia<Hw, Storage> media_;
  Staging<BootMedia<Hw, Storage>> flash_;
  Staging<BootMedia<Hw, Storage>> staged_;
  Staging<BootMedia<Hw, Storage>> golden_;
  SlotStore slots_;
  BootContext context_{};
  HeaderPacket header_{};
  HeaderImage image_header_{};
  BootImage image_ = BootImage::kNone;
  bool claimed_ = false;
  bool factory_ = false;
  bool golden_active_ = false;
  bool failed_ = false;
  uint8_t device_key_[kKeyBytes] = {};
  uint8_t golden_key_[kKeyBytes] = {};
  BootEvent queue_[kBootQueueDepth] = {};
  uint8_t queue_head_ = 0U;
  uint8_t queue_count_ = 0U;
};

}  // namespace fota

#endif
