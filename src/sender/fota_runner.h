#ifndef FOTA_SENDER_FOTA_RUNNER_H_
#define FOTA_SENDER_FOTA_RUNNER_H_

#include <string.h>

#include "crc32.h"
#include "sender/fota_sender.h"
#include "sender/sender_store.h"

namespace fota {
using crc::crc32_finalize;
using crc::crc32_update;

inline constexpr uint8_t kSenderQueueDepth = 4U;
inline constexpr uint8_t kSenderPassBound = 16U;

enum class SenderTimerKind : uint8_t { kNone, kStart, kAck, kPoll };

enum class StreamPreparation : uint8_t {
  kReady,
  kPending,
  kHistorical,
  kNoMatch,
  kInvalidImage,
  kStorage
};

struct SenderProgress {
  bool start_accepted;
  uint32_t retries;
  uint32_t ack_ms;
};

template <typename Hw>
class SenderRunner {
 public:
  explicit SenderRunner(Hw& hw) : hw_(hw) {}

  [[nodiscard]] FotaStatus Open(const uint8_t* device_key) {
    if (device_key == nullptr) {
      return FotaStatus::kInvalidArgument;
    }
    memcpy(device_key_, device_key, kKeyBytes);
    control_.device = config::kControlDevice;
    control_.key_version = static_cast<uint8_t>(config::kControlKeyVersion);
    if (DeriveControlKeys(device_key_, control_.device, control_.key_version,
                          control_.keys) != FotaStatus::kOk) {
      return FotaStatus::kInvalidState;
    }
    return store_.Open(control_);
  }

  [[nodiscard]] FotaStatus Begin(const uint8_t* device_key) {
    return Open(device_key) == FotaStatus::kOk ? PrepareEmbedded()
                                               : FotaStatus::kInvalidState;
  }

  [[nodiscard]] FotaStatus PrepareEmbedded() {
    if (ReadImageCrc(image_crc_) != FotaStatus::kOk ||
        SealImage(image_crc_) != FotaStatus::kOk) {
      return FotaStatus::kInvalidState;
    }
    ResetTransfer();
    SenderSnapshot snapshot{};
    const bool loaded = Journal(snapshot);
    const FotaStatus status = Restore(snapshot, loaded);
    if (context_.reason == SenderReason::kInstallError) ResetTransfer();
    return status;
  }

  [[nodiscard]] bool Journal(SenderSnapshot& snapshot) const {
    return store_.Load(snapshot) == FotaStatus::kOk;
  }

  [[nodiscard]] StreamPreparation PrepareStream(uint32_t crc, bool recover) {
    SenderSnapshot snapshot{};
    if (!Journal(snapshot)) return StreamPreparation::kStorage;
    if (snapshot.has_pending && !recover) return StreamPreparation::kPending;
    if (recover && !snapshot.has_header) return StreamPreparation::kNoMatch;
    if (SealImage(crc) != FotaStatus::kOk)
      return StreamPreparation::kInvalidImage;
    ResetTransfer();
    if (!recover) return StreamPreparation::kReady;
    BuildHeader(snapshot.counter);
    if (memcmp(snapshot.header, header_bytes_, sizeof header_bytes_) != 0)
      return StreamPreparation::kNoMatch;
    if (Restore(snapshot, true) != FotaStatus::kOk)
      return StreamPreparation::kStorage;
    return snapshot.has_result ? StreamPreparation::kHistorical
                               : StreamPreparation::kReady;
  }

  [[nodiscard]] FotaStatus StartUpdate() {
    if (context_.state != SenderState::kIdle || context_.request_present)
      return FotaStatus::kInvalidState;
    SenderSnapshot snapshot{};
    if (store_.Load(snapshot) != FotaStatus::kOk) {
      return FotaStatus::kStorageFailure;
    }
    if (snapshot.has_pending || snapshot.counter == UINT32_MAX)
      return FotaStatus::kInvalidState;
    SenderEvent event{};
    event.kind = SenderEventKind::kStartUpdate;
    event.has_session = true;
    event.session = snapshot.counter + 1U;
    event.size = hw_.ImageSize();
    return Push(event);
  }

  [[nodiscard]] FotaStatus Retry() {
    SenderSnapshot snapshot{};
    SenderEvent event{};
    event.kind = SenderEventKind::kRetry;
    event.ok = store_.Load(snapshot) == FotaStatus::kOk;
    event.has_session = true;
    event.session = snapshot.counter + 1U;
    event.size = hw_.ImageSize();
    event.now = hw_.NowMs();
    event.deadline = event.now + config::kTimingResultMs;
    return Push(event);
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
    OnTimers(now);
    Drain();
  }

  [[nodiscard]] const SenderContext& context() const { return context_; }
  [[nodiscard]] bool confirmed() const { return context_.confirmed; }
  [[nodiscard]] SenderProgress progress() const { return progress_; }
  [[nodiscard]] uint32_t image_crc() const { return image_crc_; }
  [[nodiscard]] StatusReport remote() const { return remote_; }

 private:
  void ResetTransfer() {
    context_ = MakeSenderContext(DefaultSenderLimits());
    progress_ = {};
    remote_ = {};
    tx_active_ = false;
    tx_op_ = ActionKind::kNone;
    timer_.kind = SenderTimerKind::kNone;
    queue_count_ = 0U;
  }

  uint16_t ChunkLength(uint32_t offset, uint32_t size) const {
    return static_cast<uint16_t>((size - offset < config::kChunkSizeBytes)
                                     ? size - offset
                                     : config::kChunkSizeBytes);
  }

  FotaStatus ReadImageCrc(uint32_t& value) {
    const uint32_t size = hw_.ImageSize();
    uint8_t chunk[config::kChunkSizeBytes];
    uint32_t crc = crc::CRC32_INITIAL;
    if (!Transferable(size)) return FotaStatus::kInvalidArgument;
    for (uint32_t offset = 0U; offset < size;
         offset += config::kChunkSizeBytes) {
      const uint16_t length = ChunkLength(offset, size);
      if (!hw_.ReadImage(offset, chunk, length)) {
        return FotaStatus::kStorageFailure;
      }
      crc = crc32_update(chunk, length, crc);
    }
    value = crc32_finalize(crc);
    return FotaStatus::kOk;
  }

  FotaStatus SealImage(uint32_t expected_crc) {
    const uint32_t size = hw_.ImageSize();
    uint8_t chunk[config::kChunkSizeBytes];
    uint32_t crc = crc::CRC32_INITIAL;
    FirmwareHmac hmac;
    if (!Transferable(size) ||
        hmac.Start(device_key_, hw_.FirmwareVersion(), size, expected_crc) !=
            FotaStatus::kOk) {
      return FotaStatus::kInvalidArgument;
    }
    for (uint32_t offset = 0U; offset < size;
         offset += config::kChunkSizeBytes) {
      const uint16_t length = ChunkLength(offset, size);
      if (!hw_.ReadImage(offset, chunk, length) ||
          hmac.Append(chunk, length) != FotaStatus::kOk) {
        return FotaStatus::kStorageFailure;
      }
      crc = crc32_update(chunk, length, crc);
    }
    image_crc_ = crc32_finalize(crc);
    return image_crc_ == expected_crc ? hmac.Finish(device_key_, image_tag_)
                                      : FotaStatus::kInvalidArgument;
  }

  void BuildHeader(uint32_t session) {
    header_.session_id = session;
    header_.firmware_size = hw_.ImageSize();
    header_.firmware_version = hw_.FirmwareVersion();
    header_.image_crc32 = image_crc_;
    memcpy(header_.image_hmac, image_tag_, kTagBytes);
    (void)EncodeHeader(header_, header_bytes_, sizeof header_bytes_);
  }

  FotaStatus Restore(const SenderSnapshot& snapshot, bool ok) {
    SenderEvent event{};
    event.kind = SenderEventKind::kInit;
    event.ok = ok;
    event.has_session = event.ok && (snapshot.counter != 0U);
    event.session = snapshot.counter;
    event.size = snapshot.has_header ? hw_.ImageSize() : 0U;
    event.has_packet = snapshot.has_pending;
    if (event.has_session) BuildHeader(snapshot.counter);
    if (snapshot.has_header) {
      (void)DecodeHeader(snapshot.header, sizeof snapshot.header, header_);
      memcpy(header_bytes_, snapshot.header, sizeof header_bytes_);
    }
    if (snapshot.has_result) {
      if (VerifyStatus(control_, header_, snapshot.result, kStatusSize,
                       remote_) != FotaStatus::kOk)
        return FotaStatus::kStorageFailure;
      event.terminal =
          remote_.success ? TerminalResult::kSuccess : TerminalResult::kError;
    }
    if (snapshot.has_pending) {
      memcpy(install_, snapshot.pending, kInstallSize);
      context_.deadline = hw_.NowMs() + config::kTimingResultMs;
    }
    return Push(event);
  }

  FotaStatus Push(const SenderEvent& event) {
    if (queue_count_ >= kSenderQueueDepth) {
      return FotaStatus::kInvalidState;
    }
    queue_[(queue_head_ + queue_count_) % kSenderQueueDepth] = event;
    ++queue_count_;
    Drain();
    return FotaStatus::kOk;
  }

  void Drain() {
    for (uint8_t pass = 0U; (pass < kSenderPassBound) && (queue_count_ != 0U);
         ++pass) {
      const SenderEvent event = queue_[queue_head_];
      queue_head_ =
          static_cast<uint8_t>((queue_head_ + 1U) % kSenderQueueDepth);
      --queue_count_;
      const SenderContext previous = context_;
      ActionList actions{};
      if (StepSender(context_, event, actions) != FotaStatus::kOk) {
        continue;
      }
      Observe(previous, event);
      for (uint8_t index = 0U; index < actions.count; ++index) {
        Execute(actions.items[index]);
      }
    }
  }

  void Observe(const SenderContext& previous, const SenderEvent& event) {
    if (previous.state == SenderState::kStarting &&
        context_.state == SenderState::kSending)
      progress_.start_accepted = true;
    if (context_.start_left < previous.start_left ||
        context_.page_left < previous.page_left)
      ++progress_.retries;
    if (event.kind == SenderEventKind::kPageAck &&
        context_.pages_done > previous.pages_done)
      progress_.ack_ms = event.now - ack_started_;
  }

  SenderEvent Make(SenderEventKind kind, uint32_t ticket) const {
    SenderEvent event{};
    event.kind = kind;
    event.ticket = ticket;
    event.now = hw_.NowMs();
    return event;
  }

  void Enqueue(const SenderEvent& event) {
    if (queue_count_ < kSenderQueueDepth) {
      queue_[(queue_head_ + queue_count_) % kSenderQueueDepth] = event;
      ++queue_count_;
    }
  }

  void Transmit(const uint8_t* packet, uint8_t length, ActionKind op,
                uint32_t ticket) {
    timer_.kind = SenderTimerKind::kNone;
    tx_op_ = op;
    tx_ticket_ = ticket;
    tx_active_ = hw_.RadioSend(packet, length);
    if (!tx_active_) {
      OnTxDone(hw_.NowMs());
    }
  }

  void Arm(SenderTimerKind kind, uint32_t delay_ms, uint32_t ticket) {
    timer_.kind = kind;
    timer_.deadline = hw_.NowMs() + delay_ms;
    timer_.ticket = ticket;
  }

  void Execute(const Action& action) {
    if (config::kDebugEnabled) {
      hw_.Log("S", static_cast<uint32_t>(action.kind), action.ticket);
    }
    const ActionKind kind = action.kind;
    if (kind == ActionKind::kAllocateSession) {
      SaveCounter(action.ticket);
    } else if (kind == ActionKind::kSendStart) {
      BuildHeader(context_.session);
      Transmit(header_bytes_, config::kHeaderSize, kind, action.ticket);
    } else if (kind == ActionKind::kSendRound) {
      SendFragment(action);
    } else if (kind == ActionKind::kWaitAck) {
      ack_started_ = hw_.NowMs();
      Arm(SenderTimerKind::kAck, config::kTimingAckWindowMs, action.ticket);
    } else if (kind == ActionKind::kSaveInstall) {
      SaveInstall(action.ticket);
    } else if ((kind == ActionKind::kFirstInstall) ||
               (kind == ActionKind::kPollInstall)) {
      Transmit(install_, static_cast<uint8_t>(kInstallSize), kind,
               action.ticket);
    } else if (kind == ActionKind::kSaveResult) {
      SaveResult(action.ticket);
    } else if (kind == ActionKind::kRetryExhausted) {
      Enqueue(Make(SenderEventKind::kRetryExhausted, action.ticket));
    }
  }

  void SaveCounter(uint32_t ticket) {
    SenderSnapshot snapshot{};
    snapshot.counter = context_.session;
    SenderEvent event = Make(SenderEventKind::kSessionSaved, ticket);
    event.ok = store_.Save(snapshot) == FotaStatus::kOk;
    Enqueue(event);
  }

  void SendFragment(const Action& action) {
    DataPacket data{};
    const uint32_t size = hw_.ImageSize();
    const uint32_t offset = action.arg0 * config::kChunkSizeBytes;
    const uint32_t used = (offset >= size)
                              ? 0U
                              : (((size - offset) < config::kChunkSizeBytes)
                                     ? (size - offset)
                                     : config::kChunkSizeBytes);
    data.session_id = context_.session;
    data.fragment_index = static_cast<uint16_t>(action.arg0);
    data.payload_len = static_cast<uint8_t>(config::kChunkSizeBytes);
    memset(data.payload, kErasedByte, sizeof data.payload);
    uint8_t packet[config::kDataSize];
    if (((used != 0U) &&
         !hw_.ReadImage(offset, data.payload, static_cast<uint16_t>(used))) ||
        (EncodeData(data, packet, sizeof packet) != FotaStatus::kOk)) {
      Enqueue(Make(SenderEventKind::kPageSent, action.ticket));
      return;
    }
    Transmit(packet, config::kDataSize, ActionKind::kSendRound, action.ticket);
  }

  void SaveInstall(uint32_t ticket) {
    SenderSnapshot snapshot{};
    snapshot.counter = context_.session;
    snapshot.has_header = true;
    memcpy(snapshot.header, header_bytes_, config::kHeaderSize);
    snapshot.has_pending = true;
    SenderEvent event = Make(SenderEventKind::kInstallSaved, ticket);
    const bool built = EncodeInstallRequest(control_, header_, install_,
                                            sizeof install_) == FotaStatus::kOk;
    memcpy(snapshot.pending, install_, kInstallSize);
    event.has_packet = built;
    event.deadline = event.now + config::kTimingResultMs;
    if (!built || (store_.Save(snapshot) != FotaStatus::kOk)) {
      event.kind = SenderEventKind::kInstallSaveFailed;
    }
    Enqueue(event);
  }

  void SaveResult(uint32_t ticket) {
    SenderSnapshot snapshot{};
    snapshot.counter = context_.session;
    snapshot.has_header = true;
    memcpy(snapshot.header, header_bytes_, config::kHeaderSize);
    snapshot.has_result = true;
    memcpy(snapshot.result, status_, kStatusSize);
    SenderEvent event = Make(SenderEventKind::kResultSaved, ticket);
    event.terminal =
        status_success_ ? TerminalResult::kSuccess : TerminalResult::kError;
    if (store_.Save(snapshot) != FotaStatus::kOk) {
      event.kind = SenderEventKind::kResultSaveFailed;
    }
    Enqueue(event);
  }

  void OnTxDone(uint32_t now) {
    (void)now;
    if (tx_op_ == ActionKind::kSendStart) {
      Arm(SenderTimerKind::kStart, config::kTimingStartTimeoutMs, tx_ticket_);
    } else if (tx_op_ == ActionKind::kSendRound) {
      Enqueue(Make(SenderEventKind::kPageSent, tx_ticket_));
    } else if (tx_op_ == ActionKind::kFirstInstall) {
      Enqueue(Make(SenderEventKind::kInstallTxDone, tx_ticket_));
      Arm(SenderTimerKind::kPoll, config::kTimingPollMs, tx_ticket_);
    } else if (tx_op_ == ActionKind::kPollInstall) {
      Arm(SenderTimerKind::kPoll, config::kTimingPollMs, tx_ticket_);
    }
    tx_op_ = ActionKind::kNone;
  }

  void OnPacket(const uint8_t* packet, uint8_t length, uint32_t now) {
    const PacketKind kind = ClassifyPacket(packet, length);
    SenderEvent event = Make(SenderEventKind::kFragmentFailed, kNoTicket);
    event.now = now;
    if (kind == PacketKind::kStartReply) {
      bool accepted = false;
      uint16_t page = kNoPage;
      if (DecodeStartReply(packet, length, header_bytes_, config::kHeaderSize,
                           accepted, page) != FotaStatus::kOk) {
        return;
      }
      event.kind =
          accepted ? SenderEventKind::kStartAck : SenderEventKind::kStartNack;
      event.page = accepted ? static_cast<int32_t>(page) : -1;
    } else if (kind == PacketKind::kFeedback) {
      FeedbackPacket feedback{};
      if ((DecodeFeedback(packet, length, feedback) != FotaStatus::kOk) ||
          (feedback.window_index >=
           (PageCount(hw_.ImageSize()) * kWindowsPerPage))) {
        return;
      }
      event.kind = (feedback.missing_bitmap == 0U) ? SenderEventKind::kPageAck
                                                   : SenderEventKind::kPageNack;
      event.session = feedback.session_id;
      event.page = feedback.window_index;
      event.mask = feedback.missing_bitmap;
      event.ticket = context_.ticket;
      event.has_session = true;
    } else if (kind == PacketKind::kStatus) {
      if (!OnStatus(packet, length, event)) {
        return;
      }
    } else {
      return;
    }
    if (event.kind != SenderEventKind::kPageAck &&
        event.kind != SenderEventKind::kPageNack) {
      event.has_session = true;
      event.session = context_.session;
    }
    Enqueue(event);
  }

  bool OnStatus(const uint8_t* packet, uint8_t length, SenderEvent& event) {
    StatusReport report{};
    if (VerifyStatus(control_, header_, packet, length, report) !=
        FotaStatus::kOk) {
      return false;
    }
    event.ok = true;
    event.has_packet = true;
    if (report.phase == StatusPhase::kInstall) {
      if (!context_.request_present) return false;
      event.kind = report.success ? SenderEventKind::kStatusSuccess
                                  : SenderEventKind::kStatusError;
      memcpy(status_, packet, kStatusSize);
      status_success_ = report.success;
    } else {
      const bool negotiating = context_.state == SenderState::kStarting &&
                               report.phase == StatusPhase::kNegotiation;
      // TX completion can be queued immediately before this packet.
      const bool writing =
          (context_.state == SenderState::kWaitAck ||
           context_.state == SenderState::kSending) &&
          report.phase == StatusPhase::kPage &&
          (report.page == kNoPage || report.page == context_.page);
      if (!negotiating && !writing) return false;
      event.kind = SenderEventKind::kStatusError;
      event.page = (report.page == kNoPage)
                       ? static_cast<int32_t>(context_.page)
                       : static_cast<int32_t>(report.page);
      event.has_packet = false;
    }
    remote_ = report;
    return true;
  }

  void OnTimers(uint32_t now) {
    if ((timer_.kind != SenderTimerKind::kNone) &&
        TimeAtOrAfter(now, timer_.deadline)) {
      const SenderTimerKind kind = timer_.kind;
      timer_.kind = SenderTimerKind::kNone;
      SenderEvent event = Make(SenderEventKind::kAckTimeout, timer_.ticket);
      if (kind == SenderTimerKind::kStart) {
        event.kind = SenderEventKind::kStartTimeout;
      } else if (kind == SenderTimerKind::kPoll) {
        event.kind = SenderEventKind::kPollDue;
      }
      Enqueue(event);
    }
    const bool awaiting = ((context_.state == SenderState::kRequestInstall) ||
                           (context_.state == SenderState::kWaitResult)) &&
                          context_.request_present;
    if (awaiting && TimeAtOrAfter(now, context_.deadline)) {
      Enqueue(Make(SenderEventKind::kResultTimeout, kNoTicket));
    }
  }

  struct Timer {
    SenderTimerKind kind = SenderTimerKind::kNone;
    uint32_t deadline = 0U;
    uint32_t ticket = 0U;
  };

  Hw& hw_;
  SenderContext context_{};
  SenderProgress progress_{};
  StatusReport remote_{};
  uint32_t ack_started_ = 0U;
  SenderStore store_;
  ControlContext control_{};
  HeaderPacket header_{};
  uint8_t device_key_[kKeyBytes] = {};
  uint8_t image_tag_[kTagBytes] = {};
  uint8_t header_bytes_[config::kHeaderSize] = {};
  uint8_t install_[kInstallSize] = {};
  uint8_t status_[kStatusSize] = {};
  uint32_t image_crc_ = 0U;
  bool status_success_ = false;
  bool tx_active_ = false;
  ActionKind tx_op_ = ActionKind::kNone;
  uint32_t tx_ticket_ = 0U;
  Timer timer_{};
  SenderEvent queue_[kSenderQueueDepth] = {};
  uint8_t queue_head_ = 0U;
  uint8_t queue_count_ = 0U;
};

}  // namespace fota

#endif
