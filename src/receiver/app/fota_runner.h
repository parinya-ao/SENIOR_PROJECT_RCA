#ifndef FOTA_RECEIVER_FOTA_RUNNER_H_
#define FOTA_RECEIVER_FOTA_RUNNER_H_

#include <string.h>

#include "receiver/app/fota_receiver.h"
#include "receiver/app/staging.h"
#include "shared/fota/control.h"
#include "shared/fota/policy.h"
#include "shared/fota/slot_record.h"

namespace fota {

inline constexpr uint8_t kReceiverQueueDepth = 6U;
inline constexpr uint8_t kReceiverPassBound = 24U;

template <typename Hw, typename Storage>
class ReceiverRunner {
 public:
  ReceiverRunner(Hw& hw, Storage& storage, uint64_t stage_base)
      : hw_(hw), staging_(storage, stage_base) {}

  [[nodiscard]] FotaStatus Begin(const uint8_t* device_key) {
    if (device_key == nullptr) {
      return FotaStatus::kInvalidArgument;
    }
    memcpy(device_key_, device_key, kKeyBytes);
    control_.device = config::kControlDevice;
    control_.key_version = static_cast<uint8_t>(config::kControlKeyVersion);
    if ((DeriveControlKeys(device_key_, control_.device, control_.key_version,
                           control_.keys) != FotaStatus::kOk) ||
        (slots_.Open(control_.device, control_.key_version) !=
         FotaStatus::kOk)) {
      return FotaStatus::kInvalidState;
    }
    // Once per cold journal, before any operation deadline exists: program the
    // spare slot now so the first checkpoint does not program a whole record.
    (void)slots_.PrepareSpare();
    context_ = MakeReceiverContext(DefaultReceiverLimits());
    return Restore();
  }

  void Poll() {
    const uint32_t now = hw_.NowMs();
    if (tx_active_ && hw_.RadioSendDone()) {
      tx_active_ = false;
      OnTxDone(now);
    }
    uint8_t packet[kMaxPacketBytes];
    uint8_t length = 0U;
    if (!tx_active_ && hw_.RadioReceive(packet, kMaxPacketBytes, length)) {
      OnPacket(packet, length, now);
    }
    OnReplyTimer(now);
    Drain();
  }

  [[nodiscard]] const ReceiverContext& context() const { return context_; }
  [[nodiscard]] uint32_t installed_session() const {
    return installed_session_;
  }

 private:
  ReceiverEvent Make(ReceiverEventKind kind, uint32_t ticket) const {
    ReceiverEvent event{};
    event.kind = kind;
    event.ticket = ticket;
    event.now = hw_.NowMs();
    event.has_session = context_.has_session;
    event.session = context_.session;
    event.image = context_.image;
    return event;
  }

  void Enqueue(const ReceiverEvent& event) {
    if (queue_count_ < kReceiverQueueDepth) {
      queue_[(queue_head_ + queue_count_) % kReceiverQueueDepth] = event;
      ++queue_count_;
    }
  }

  FotaStatus Restore() {
    Slot slot{};
    bool present = false;
    ReceiverEvent event{};
    event.kind = ReceiverEventKind::kInit;
    event.now = hw_.NowMs();
    event.ok = slots_.Load(slot, present) == FotaStatus::kOk && present;
    if (event.ok) {
      HeaderPacket installed{};
      if (!slot.active_golden && slot.active.present &&
          DecodeHeader(slot.active.bytes, config::kHeaderSize, installed) ==
              FotaStatus::kOk) {
        installed_session_ = installed.session_id;
      }
      HeaderPacket header{};
      const bool staged =
          slot.candidate.present && (slot.kind != SlotKind::kInstall) &&
          (DecodeHeader(slot.candidate.bytes, config::kHeaderSize, header) ==
           FotaStatus::kOk);
      if (staged && (slot.pages_done == PageCount(header.firmware_size))) {
        event.has_session = true;
        event.session = header.session_id;
        event.size = header.firmware_size;
        event.page = static_cast<int32_t>(slot.pages_done);
        memcpy(event.image.bytes, slot.candidate.bytes, config::kHeaderSize);
        candidate_ = slot.candidate;
        candidate_header_ = header;
      }
      event.saved_result = (slot.kind == SlotKind::kInstall) &&
                           SameBytes(slot.outcome, slot.candidate) &&
                           AuthenticateActive(slot);
    }
    Enqueue(event);
    Drain();
    return event.ok ? FotaStatus::kOk : FotaStatus::kStorageFailure;
  }

  static bool SameBytes(const HeaderImage& a, const HeaderImage& b) {
    return (a.present == b.present) &&
           (!a.present || (memcmp(a.bytes, b.bytes, config::kHeaderSize) == 0));
  }

  bool AuthenticateActive(const Slot& slot) {
    struct Flash {
      Hw& hw;
      bool read(uint64_t offset, uint8_t* out, uint16_t length) {
        return offset <= UINT32_MAX &&
               hw.FlashRead(static_cast<uint32_t>(offset), out, length);
      }
    } flash{hw_};
    Staging<Flash> active(flash, config::kAppStart);
    HeaderPacket header{};
    uint32_t crc = 0U;
    uint8_t golden_key[kKeyBytes];
    if (!slot.active.present ||
        DecodeHeader(slot.active.bytes, config::kHeaderSize, header) !=
            FotaStatus::kOk ||
        DeriveGoldenKey(device_key_, control_.device, control_.key_version,
                        golden_key) != FotaStatus::kOk)
      return false;
    const bool verified =
        active.Authenticate(header,
                            slot.active_golden ? golden_key : device_key_,
                            crc) == FotaStatus::kOk;
    memset(golden_key, 0, sizeof golden_key);
    return verified;
  }

  void Drain() {
    for (uint8_t pass = 0U; (pass < kReceiverPassBound) && (queue_count_ != 0U);
         ++pass) {
      const ReceiverEvent event = queue_[queue_head_];
      queue_head_ =
          static_cast<uint8_t>((queue_head_ + 1U) % kReceiverQueueDepth);
      --queue_count_;
      ActionList actions{};
      if (StepReceiver(context_, event, actions) != FotaStatus::kOk) {
        continue;
      }
      for (uint8_t index = 0U; index < actions.count; ++index) {
        Execute(actions.items[index]);
      }
    }
  }

  bool Fresh(const HeaderPacket& header, const uint8_t* encoded) const {
    Slot slot{};
    bool present = false;
    if (slots_.Load(slot, present) != FotaStatus::kOk || !present ||
        slot.kind == SlotKind::kInstall || header.session_id <= slot.consumed) {
      return false;
    }
    HeaderPacket active{};
    if (slot.active.present &&
        DecodeHeader(slot.active.bytes, config::kHeaderSize, active) !=
            FotaStatus::kOk) {
      return false;  // An unreadable active header cannot prove a newer image.
    }
    if (RollsBack(config::kPolicyAntiRollback, slot.active.present,
                  active.firmware_version, header.firmware_version)) {
      return false;
    }
    HeaderPacket saved{};
    return !slot.candidate.present ||
           (DecodeHeader(slot.candidate.bytes, config::kHeaderSize, saved) ==
                FotaStatus::kOk &&
            (header.session_id > saved.session_id ||
             memcmp(slot.candidate.bytes, encoded, config::kHeaderSize) == 0));
  }

  void OnPacket(const uint8_t* packet, uint8_t length, uint32_t now) {
    const PacketKind kind = ClassifyPacket(packet, length);
    if (kind == PacketKind::kHeader) {
      OnStart(packet, length, now);
    } else if (kind == PacketKind::kData) {
      OnData(packet, length, now);
    } else if (kind == PacketKind::kInstall) {
      OnInstall(packet, length, now);
    }
  }

  void OnStart(const uint8_t* packet, uint8_t length, uint32_t now) {
    HeaderPacket header{};
    if (DecodeHeader(packet, length, header) != FotaStatus::kOk) {
      return;
    }
    ReceiverEvent event = Make(ReceiverEventKind::kStart, kNoTicket);
    event.now = now;
    event.ok = true;
    event.has_session = true;
    event.session = header.session_id;
    event.size = header.firmware_size;
    event.fresh = Fresh(header, packet);
    memcpy(event.image.bytes, packet, config::kHeaderSize);
    if ((context_.state == ReceiverState::kIdle ||
         StartSupersedes(context_, event)) &&
        event.fresh) {
      candidate_.present = true;
      memcpy(candidate_.bytes, packet, config::kHeaderSize);
      candidate_header_ = header;
    }
    memcpy(start_packet_, packet, config::kHeaderSize);
    Enqueue(event);
  }

  Round BuildRound(uint32_t page, uint32_t fragment, uint32_t now) const {
    const uint32_t start = now - config::kTimingDataAirtimeMs;
    const uint32_t end = start + config::kTimingSlotMs;
    const uint32_t closes = end + config::kTimingAckWindowMs;
    Round round{
        page,
        start,
        end + config::kTimingTurnaroundMs + config::kTimingLaunchToleranceMs,
        closes - config::kTimingFeedbackAirtimeMs - config::kTimingMarginMs -
            config::kTimingLaunchToleranceMs,
        true,
        closes,
        fragment};
    const bool same =
        context_.has_round && (context_.round.page == page) &&
        (context_.round.window == fragment) &&
        (((start >= context_.round.start) ? (start - context_.round.start)
                                          : (context_.round.start - start)) <=
         config::kTimingLaunchToleranceMs);
    return same ? context_.round : round;
  }

  void OnData(const uint8_t* packet, uint8_t length, uint32_t now) {
    DataPacket data{};
    if (!candidate_.present ||
        (DecodeData(packet, length, data) != FotaStatus::kOk) ||
        (data.session_id != candidate_header_.session_id) ||
        (data.payload_len != config::kChunkSizeBytes)) {
      return;
    }
    const uint32_t page = data.fragment_index / config::kFragmentsPerPage;
    const uint32_t fragment = data.fragment_index % config::kFragmentsPerPage;
    const uint32_t offset =
        static_cast<uint32_t>(data.fragment_index) * config::kChunkSizeBytes;
    const uint32_t used =
        (offset >= candidate_header_.firmware_size)
            ? 0U
            : (((candidate_header_.firmware_size - offset) <
                config::kChunkSizeBytes)
                   ? (candidate_header_.firmware_size - offset)
                   : config::kChunkSizeBytes);
    for (uint32_t index = used; index < config::kChunkSizeBytes; ++index) {
      if (data.payload[index] != kErasedByte) {
        return;
      }
    }
    if (page >= PageCount(candidate_header_.firmware_size)) {
      return;
    }
    ReceiverEvent event = Make(ReceiverEventKind::kFragment, kNoTicket);
    event.now = now;
    event.ok = true;
    event.page = static_cast<int32_t>(page);
    event.fragment = static_cast<int32_t>(fragment);
    event.length = data.payload_len;
    event.has_round = true;
    event.round = BuildRound(page, fragment, now);
    event.checkpoint_valid =
        (context_.pages_done != 0U) && (page == (context_.pages_done - 1U)) &&
        !context_.has_round && CheckpointConfirmed(page + 1U);
    memcpy(fragment_, data.payload, config::kChunkSizeBytes);
    Enqueue(event);
  }

  // Re-reads the whole staged prefix; used when resuming and as the fallback
  // of CheckpointConfirmed.
  bool CheckpointValid(uint32_t pages) {
    Slot slot{};
    bool present = false;
    uint32_t crc = 0U;
    const bool valid = (slots_.Load(slot, present) == FotaStatus::kOk) &&
                       present && (slot.pages_done == pages) &&
                       (staging_.StagedCrc32(pages, crc) == FotaStatus::kOk) &&
                       (crc == slot.staged_crc);
    if (valid) {
      journal_pages_ = pages;
      journal_crc_ = crc;
    }
    return valid;
  }

  // The journal reads back the pages and CRC this run last saved or validated:
  // no SD read. Anything else is checked against the staged prefix.
  bool CheckpointConfirmed(uint32_t pages) {
    Slot slot{};
    bool present = false;
    if ((slots_.Load(slot, present) != FotaStatus::kOk) || !present ||
        (slot.pages_done != pages)) {
      return false;
    }
    if ((journal_pages_ == pages) && (slot.staged_crc == journal_crc_) &&
        SameBytes(slot.candidate, candidate_)) {
      return true;
    }
    return CheckpointValid(pages);
  }

  void OnInstall(const uint8_t* packet, uint8_t length, uint32_t now) {
    ReceiverEvent event = Make(ReceiverEventKind::kInstall, kNoTicket);
    event.now = now;
    Slot slot{};
    bool present = false;
    HeaderPacket outcome{};
    if ((slots_.Load(slot, present) == FotaStatus::kOk) && present &&
        slot.outcome.present &&
        (DecodeHeader(slot.outcome.bytes, config::kHeaderSize, outcome) ==
         FotaStatus::kOk) &&
        (VerifyInstallRequest(control_, outcome, packet, length) ==
         FotaStatus::kOk)) {
      event.ok = true;
      event.saved_result = true;
      event.has_session = true;
      event.session = outcome.session_id;
      memcpy(event.image.bytes, slot.outcome.bytes, config::kHeaderSize);
      event.has_result_reason = AuthenticateActive(slot);
      event.result_reason =
          SameBytes(slot.active, slot.outcome) ? slot.reason : kStatusError;
      replay_header_ = outcome;
      Enqueue(event);
      return;
    }
    if (!candidate_.present ||
        (VerifyInstallRequest(control_, candidate_header_, packet, length) !=
         FotaStatus::kOk)) {
      return;
    }
    event.ok = true;
    event.fresh = true;
    Enqueue(event);
  }

  void OnReplyTimer(uint32_t now) {
    if (reply_pending_ && context_.has_round &&
        (context_.round_id == reply_ticket_) &&
        TimeAtOrAfter(now, context_.round.opens)) {
      reply_pending_ = false;
      ReceiverEvent event =
          Make(ReceiverEventKind::kReplyDue, context_.round_id);
      event.has_round = true;
      event.round = context_.round;
      event.radio_ready = !tx_active_;
      Enqueue(event);
    }
  }

  void OnTxDone(uint32_t now) {
    ReceiverEvent event = Make(ReceiverEventKind::kTxDone, tx_ticket_);
    event.now = now;
    if (tx_is_start_reply_) {
      event.kind = ReceiverEventKind::kStartAckSent;
    }
    tx_is_start_reply_ = false;
    Enqueue(event);
  }

  void Transmit(const uint8_t* packet, uint8_t length, uint32_t ticket,
                bool start_reply) {
    tx_ticket_ = ticket;
    tx_is_start_reply_ = start_reply;
    tx_active_ = hw_.RadioSend(packet, length);
    if (!tx_active_) {
      Enqueue(Make(ReceiverEventKind::kTxFailed, ticket));
    }
  }

  void SendStatus(const HeaderPacket& header, const StatusReport& report,
                  uint32_t ticket) {
    uint8_t packet[kStatusSize];
    if (EncodeStatus(control_, header, report, packet, sizeof packet) ==
        FotaStatus::kOk) {
      Transmit(packet, static_cast<uint8_t>(kStatusSize), ticket, false);
    }
  }

  void Complete(uint32_t ticket, bool ok, int32_t page) {
    ReceiverEvent event = Make(ReceiverEventKind::kOpDone, ticket);
    event.ok = ok;
    event.page = page;
    Enqueue(event);
  }

  void Execute(const Action& action) {
    if (config::kDebugEnabled) {
      hw_.Log("R", static_cast<uint32_t>(action.kind), action.ticket);
    }
    ExecuteRadio(action);
    ExecuteStorage(action);
    ExecuteCommit(action);
  }

  void ExecuteRadio(const Action& action) {
    const ActionKind kind = action.kind;
    uint8_t packet[kStartReplySize];
    if (kind == ActionKind::kReplyDue) {
      reply_pending_ = true;
      reply_ticket_ = action.ticket;
    } else if ((kind == ActionKind::kStartAck) &&
               (EncodeStartReply(start_packet_, config::kHeaderSize, true,
                                 static_cast<uint16_t>(action.arg0), packet,
                                 sizeof packet) == FotaStatus::kOk)) {
      Transmit(packet, static_cast<uint8_t>(kStartReplySize), 0U, true);
    } else if ((kind == ActionKind::kStartNack) &&
               (EncodeStartReply(start_packet_, config::kHeaderSize, false, 0U,
                                 packet, sizeof packet) == FotaStatus::kOk)) {
      Transmit(packet, static_cast<uint8_t>(kStartReplySize), 0U, true);
    } else if (kind == ActionKind::kPageAck) {
      FeedbackPacket feedback{candidate_header_.session_id,
                              static_cast<uint16_t>(action.arg0), 0U};
      uint8_t out[config::kFeedbackSize];
      if (EncodeFeedback(feedback, out, sizeof out) == FotaStatus::kOk) {
        Transmit(out, config::kFeedbackSize, action.ticket, false);
      }
    } else if (kind == ActionKind::kStatusError) {
      if (action.ticket != 0U) {
        SendStatus(
            candidate_header_,
            {StatusPhase::kPage, false, 1U, static_cast<uint16_t>(action.arg0)},
            action.ticket);
      } else {
        const auto phase = context_.install_accepted
                               ? StatusPhase::kInstall
                               : StatusPhase::kNegotiation;
        SendStatus(candidate_header_, {phase, false, 1U, kNoPage}, 0U);
      }
    } else if (kind == ActionKind::kRestoreRx) {
      Enqueue(Make(hw_.RestoreRx() ? ReceiverEventKind::kRxReady
                                   : ReceiverEventKind::kRxRecoveryFailed,
                   action.ticket));
    } else if (kind == ActionKind::kReplayResult) {
      SendStatus(replay_header_,
                 {StatusPhase::kInstall, action.arg0 == 0U,
                  static_cast<uint8_t>(action.arg0), kNoPage},
                 0U);
    }
  }

  void ExecuteStorage(const Action& action) {
    const ActionKind kind = action.kind;
    if (kind == ActionKind::kPrecheck) {
      const int32_t resume = Precheck();
      Complete(action.ticket, resume >= 0, resume);
    } else if (kind == ActionKind::kStoreFragment) {
      if (action.arg0 < config::kFragmentsPerPage) {
        memcpy(
            &page_[static_cast<size_t>(action.arg0) * config::kChunkSizeBytes],
            fragment_, config::kChunkSizeBytes);
      }
    } else if (kind == ActionKind::kClearPage) {
      memset(page_, 0, sizeof page_);
    } else if (kind == ActionKind::kSdWrite) {
      Complete(action.ticket,
               staging_.WritePage(action.arg0, page_) == FotaStatus::kOk, 0);
    } else if (kind == ActionKind::kSdSync) {
      Complete(action.ticket, hw_.SyncStorage(), 0);
    } else if (kind == ActionKind::kSdReadback) {
      Complete(action.ticket,
               staging_.ReadbackMatches(action.arg0, page_) == FotaStatus::kOk,
               0);
    } else if (kind == ActionKind::kCheckpointWrite) {
      Complete(action.ticket,
               SaveCheckpoint(SlotKind::kCheckpoint, action.arg0), 0);
    } else if (kind == ActionKind::kCheckpointReadback) {
      Complete(action.ticket, CheckpointConfirmed(action.arg0), 0);
    }
  }

  void ExecuteCommit(const Action& action) {
    const ActionKind kind = action.kind;
    if (kind == ActionKind::kVerifyStaged) {
      uint32_t crc = 0U;
      Slot slot{};
      bool present = false;
      const bool ok =
          (slots_.Load(slot, present) == FotaStatus::kOk) && present &&
          (staging_.Authenticate(candidate_header_, device_key_, crc) ==
           FotaStatus::kOk) &&
          (crc == slot.staged_crc);
      if (ok) {
        journal_pages_ = PageCount(candidate_header_.firmware_size);
        journal_crc_ = crc;
      }
      Complete(action.ticket, ok, 0);
    } else if (kind == ActionKind::kVerifiedWrite) {
      Complete(action.ticket,
               SaveCheckpoint(SlotKind::kVerified,
                              PageCount(candidate_header_.firmware_size)),
               0);
    } else if (kind == ActionKind::kInstallWrite) {
      Complete(action.ticket,
               SaveCheckpoint(SlotKind::kInstall,
                              PageCount(candidate_header_.firmware_size)),
               0);
    } else if (kind == ActionKind::kInstallReadback) {
      Slot slot{};
      bool present = false;
      Complete(action.ticket,
               (slots_.Load(slot, present) == FotaStatus::kOk) && present &&
                   (slot.kind == SlotKind::kInstall),
               0);
    } else if (kind == ActionKind::kCloseIntent) {
      Complete(action.ticket, slots_.CloseIntent(true) == FotaStatus::kOk, 0);
    } else if (kind == ActionKind::kSoftwareReset) {
      hw_.SoftwareReset();
    } else if (kind == ActionKind::kWatchdogReset) {
      hw_.WatchdogReset();
    }
  }

  int32_t Precheck() {
    journal_pages_ = 0U;
    journal_crc_ = 0U;
    if (!candidate_.present || !Transferable(candidate_header_.firmware_size) ||
        !Fresh(candidate_header_, candidate_.bytes)) {
      return -1;
    }
    Slot slot{};
    bool present = false;
    if (slots_.Load(slot, present) != FotaStatus::kOk) {
      return -1;
    }
    if (present && (slot.candidate.present) &&
        SameBytes(slot.candidate, candidate_)) {
      return CheckpointValid(slot.pages_done)
                 ? static_cast<int32_t>(slot.pages_done)
                 : -1;
    }
    return 0;
  }

  // A checkpoint extends the journal CRC by its own page. VERIFIED and INSTALL
  // reuse the CRC that VerifyStaged just proved over the whole image. Anything
  // else (no journal baseline) re-reads the staged pages.
  bool SaveCheckpoint(SlotKind kind, uint32_t pages) {
    uint32_t crc = 0U;
    if ((kind == SlotKind::kCheckpoint) && (pages == (journal_pages_ + 1U))) {
      if (staging_.ExtendCrc32(journal_crc_, journal_pages_, crc) !=
          FotaStatus::kOk) {
        return false;
      }
    } else if (pages == journal_pages_) {
      crc = journal_crc_;
    } else if (staging_.StagedCrc32(pages, crc) != FotaStatus::kOk) {
      return false;
    }
    if (slots_.SaveProgress(kind, candidate_, pages, crc, nullptr) !=
        FotaStatus::kOk) {
      return false;
    }
    journal_pages_ = pages;
    journal_crc_ = crc;
    return true;
  }

  Hw& hw_;
  Staging<Storage> staging_;
  SlotStore slots_;
  ControlContext control_{};
  ReceiverContext context_{};
  HeaderImage candidate_{};
  HeaderPacket candidate_header_{};
  HeaderPacket replay_header_{};
  uint8_t device_key_[kKeyBytes] = {};
  uint8_t start_packet_[config::kHeaderSize] = {};
  uint8_t page_[config::kPageSizeBytes] = {};
  uint8_t fragment_[config::kChunkSizeBytes] = {};
  bool tx_active_ = false;
  bool tx_is_start_reply_ = false;
  uint32_t tx_ticket_ = 0U;
  uint32_t installed_session_ = 0U;
  uint32_t journal_pages_ = 0U;  // pages whose CRC journal_crc_ covers
  uint32_t journal_crc_ = 0U;    // finalized CRC-32 of those staged pages
  bool reply_pending_ = false;
  uint32_t reply_ticket_ = 0U;
  ReceiverEvent queue_[kReceiverQueueDepth] = {};
  uint8_t queue_head_ = 0U;
  uint8_t queue_count_ = 0U;
};

}  // namespace fota

#endif
