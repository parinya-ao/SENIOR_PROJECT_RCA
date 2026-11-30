#ifndef FOTA_SENDER_SENDER_UART_H_
#define FOTA_SENDER_SENDER_UART_H_

#include <string.h>

#include "sender/fota_runner.h"
#include "sender/fota_uart_image.h"

namespace fota {

template <typename Io, typename Hw>
class SenderUart {
 public:
  SenderUart(Io& io, UartImage<Io>& image, SenderRunner<Hw>& runner)
      : io_(io), image_(image), runner_(runner) {}

  void Ready(bool ready) { ready_ = ready; }
  bool claimed() const { return claimed_; }
  bool running() const { return running_; }

  bool Feed(int byte, bool legacy_busy = false) {
    UartFrame& input = image_.input();
    if (!input.Feed(byte)) return false;
    if (byte == '\n') Command(input.complete(), legacy_busy);
    return true;
  }

  void Poll() {
    if (!running_) return;
    runner_.Poll();
    const SenderContext& context = runner_.context();
    ReportProgress(context);
    if (image_.failed()) {
      Finish("ERROR transfer uart-chunk-failed");
    } else if (runner_.confirmed()) {
      Result("VERIFIED");
      running_ = false;
    } else if (context.state == SenderState::kError) {
      ReportError(context.reason);
    } else if (io_.NowMs() - last_output_ >= 5000U) {
      Emit("HEARTBEAT");
    }
  }

 private:
  void Command(const char* text, bool legacy_busy) {
    const char op = *text++;
    uint32_t run = 0U;
    if ((op != 'H' && op != 'S' && op != 'R') || !HexWord(text, run) ||
        run == 0U)
      return;
    if (op == 'H' && *text == '\0') {
      Handshake(run, legacy_busy);
      return;
    }
    if ((op == 'S' || op == 'R') && !legacy_busy && !running_ && ready_ &&
        run == handshake_) {
      StartCommand(text, run, op == 'R');
    }
  }

  void StartCommand(const char* text, uint32_t run, bool recover) {
    // Consume a valid handshake only when the command is complete.
    uint32_t size = 0U;
    uint32_t version = 0U;
    uint32_t crc = 0U;
    if (!HexWord(text, size) || !HexWord(text, version) ||
        !HexWord(text, crc) || *text != '\0')
      return;
    handshake_ = 0U;
    run_ = run;
    claimed_ = true;
    image_.Select(run, size, version);
    if (!Transferable(size) || version == 0U) {
      Finish("ERROR sealing invalid-image");
      return;
    }
    Prepare(crc, recover);
  }

  void Handshake(uint32_t run, bool legacy_busy) {
    SenderSnapshot snapshot{};
    const char* state = "BLOCKED";
    if (running_ || legacy_busy) {
      state = "BUSY";
    } else if (ready_ && runner_.Journal(snapshot)) {
      state = snapshot.has_pending ? "PENDING" : "READY";
      handshake_ = run;
    }
    char message[56];
    char* out = AppendText(AppendText(message, "READY "), io_.Identity());
    *out++ = ' ';
    *AppendText(out, state) = '\0';
    (void)image_.Send(run, message);
  }

  void Prepare(uint32_t crc, bool recover) {
    switch (runner_.PrepareStream(crc, recover)) {
      case StreamPreparation::kPending:
        return Finish("ERROR journal pending-install");
      case StreamPreparation::kNoMatch:
        return Finish("ERROR journal no-matching-install");
      case StreamPreparation::kStorage:
        return Finish("ERROR journal storage-failure");
      case StreamPreparation::kInvalidImage:
        return Finish(image_.failed() ? "ERROR sealing uart-chunk-failed"
                                      : "ERROR sealing invalid-image");
      case StreamPreparation::kHistorical:
        if (!runner_.remote().success) {
          ReportRemote(true);
        } else {
          Result("HISTORICAL");
        }
        return;
      case StreamPreparation::kReady:
        break;
    }
    start_reported_ = false;
    pending_reported_ = false;
    pages_ = 0U;
    if (!recover) Emit("STAGE starting");
    const FotaStatus result = recover ? runner_.Retry() : runner_.StartUpdate();
    if (result != FotaStatus::kOk) return Finish("ERROR journal cannot-start");
    running_ = true;
  }

  void ReportProgress(const SenderContext& context) {
    const SenderProgress progress = runner_.progress();
    if (progress.start_accepted && !start_reported_) {
      start_reported_ = true;
      Emit("START", &context.session, 1U);
    }
    if (context.pages_done > pages_) {
      pages_ = context.pages_done;
      const uint32_t bytes = pages_ * config::kPageSizeBytes;
      const uint32_t fields[] = {bytes < image_.size() ? bytes : image_.size(),
                                 progress.retries, progress.ack_ms};
      Emit("PAGE", fields, 3U);
    }
    if (context.request_present && !pending_reported_) {
      pending_reported_ = true;
      Emit("STAGE wait-result", &context.session, 1U);
    }
  }

  void Result(const char* kind) {
    const uint32_t fields[] = {runner_.context().session, image_.size(),
                               image_.version(), runner_.image_crc()};
    Emit(kind, fields, 4U);
  }

  void ReportRemote(bool historical) {
    const StatusReport remote = runner_.remote();
    const char* stage = historical ? "REMOTE historical" : "REMOTE install";
    if (remote.phase == StatusPhase::kNegotiation) stage = "REMOTE negotiation";
    if (remote.phase == StatusPhase::kPage) stage = "REMOTE page";
    const uint32_t reason = remote.reason;
    Emit(stage, &reason, 1U);
    running_ = false;
  }

  void ReportError(SenderReason reason) {
    switch (reason) {
      case SenderReason::kStartRejected:
        return Finish("ERROR start rejected");
      case SenderReason::kStartTimeout:
        return Finish("ERROR start no-reply");
      case SenderReason::kPageFailed:
        return Finish("ERROR page retries-exhausted");
      case SenderReason::kOutcomeUnknown:
        return Finish("ERROR wait-result outcome-unknown");
      case SenderReason::kRemoteError:
      case SenderReason::kInstallError:
        return ReportRemote(false);
      case SenderReason::kStorage:
        return Finish("ERROR journal storage-failure");
      case SenderReason::kNone:
      case SenderReason::kInvalidFile:
      case SenderReason::kCounterExhausted:
      case SenderReason::kInvariantViolated:
        return Finish("ERROR gateway cannot-continue");
    }
  }

  void Emit(const char* message, const uint32_t* values = nullptr,
            uint8_t count = 0U) {
    (void)image_.Send(run_, message, values, count);
    last_output_ = io_.NowMs();
  }

  void Finish(const char* message) {
    const uint32_t retries = runner_.progress().retries;
    Emit(message, &retries, running_ ? 1U : 0U);
    running_ = false;
  }

  Io& io_;
  UartImage<Io>& image_;
  SenderRunner<Hw>& runner_;
  uint32_t handshake_ = 0U;
  uint32_t run_ = 0U;
  uint32_t last_output_ = 0U;
  uint32_t pages_ = 0U;
  bool ready_ = false;
  bool claimed_ = false;
  bool running_ = false;
  bool start_reported_ = false;
  bool pending_reported_ = false;
};

}  // namespace fota

#endif
