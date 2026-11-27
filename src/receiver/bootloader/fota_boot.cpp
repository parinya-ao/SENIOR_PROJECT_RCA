#include "receiver/bootloader/fota_boot.h"

namespace fota {
namespace {

using namespace config;

constexpr uint32_t kInstallRetries = kBootloaderInstallRetries;

void Hold(BootContext& c, ActionList& actions) {
  actions.Clear();
  c.state = BootState::kWaitUpdi;
  c.operation = ActionKind::kNone;
  if (!actions.Push(ActionKind::kHoldUpdi, 0U, 0U, 0U)) {
    c.state = BootState::kStopped;
  }
}

void Issue(BootContext& c, ActionList& actions, ActionKind kind,
           uint32_t arg0) {
  if (!AdvanceTicket(c.ticket)) {
    Hold(c, actions);
    return;
  }
  c.operation = kind;
  if (!actions.Push(kind, arg0, 0U, c.ticket)) {
    Hold(c, actions);
  }
}

void Unsafe(BootContext& c, ActionList& actions) {
  if (c.state == BootState::kRecovery) {
    Hold(c, actions);
    return;
  }
  const uint32_t ticket = c.ticket;
  c = MakeBootContext();
  c.state = BootState::kRecovery;
  c.ticket = ticket;
  Issue(c, actions, ActionKind::kAuthenticateGolden, 0U);
}

bool Geometry(const BootEvent& e) {
  return (e.start == kAppStart) && Transferable(e.size);
}

void PageOperation(BootContext& c, ActionList& actions, ActionKind kind) {
  uint32_t address = 0U;
  if ((PageAddress(c.start, c.pages, c.page, address) != FotaStatus::kOk) ||
      (c.start != kAppStart)) {
    Unsafe(c, actions);
    return;
  }
  Issue(c, actions, kind, address);
}

void Prepare(BootContext& c, ActionList& actions) {
  c.state = BootState::kRunApp;
  Issue(c, actions, ActionKind::kPrepareHandoff, 0U);
}

void Finalize(BootContext& c, ActionList& actions) {
  c.state = BootState::kRunApp;
  c.retries_left = kInstallRetries;
  Issue(c, actions, ActionKind::kFinalizeWrite, 0U);
}

void ImageChecked(BootContext& c, const BootEvent& e, ActionList& actions) {
  if (e.ok) {
    if (c.image == BootImage::kActive) {
      Prepare(c, actions);
    } else if ((c.state == BootState::kCheck) && !c.claimed) {
      c.state = BootState::kInstall;
      c.verified = true;
      Issue(c, actions, ActionKind::kClaimWrite, 0U);
    } else {
      Finalize(c, actions);
    }
  } else if ((c.state == BootState::kCheck) &&
             (c.image == BootImage::kTarget)) {
    Issue(c, actions, ActionKind::kAuthenticateStaged, 0U);
  } else {
    Unsafe(c, actions);
  }
}

void PageFailed(BootContext& c, const BootEvent& e, ActionList& actions) {
  if ((c.state == BootState::kInstall) && e.retryable &&
      (c.retries_left != 0U)) {
    --c.retries_left;
    PageOperation(c, actions, ActionKind::kFlashErase);
  } else {
    Unsafe(c, actions);
  }
}

void PageWritten(BootContext& c, ActionList& actions) {
  if (c.operation == ActionKind::kFlashErase) {
    PageOperation(c, actions, ActionKind::kFlashWrite);
  } else if (c.operation == ActionKind::kFlashWrite) {
    PageOperation(c, actions, ActionKind::kFlashReadback);
  } else {
    const uint32_t completed = c.page + 1U;
    if (completed == c.pages) {
      Issue(c, actions, ActionKind::kAuthenticateFlash, 0U);
      return;
    }
    c.page = completed;
    c.retries_left = (c.state == BootState::kInstall) ? kInstallRetries : 0U;
    PageOperation(c, actions, ActionKind::kFlashErase);
  }
}

void MetadataInspected(BootContext& c, const BootEvent& e,
                       ActionList& actions) {
  if (e.metadata_unreadable) {
    Hold(c, actions);
    return;
  }
  const bool known =
      (e.image == BootImage::kActive) || (e.image == BootImage::kTarget);
  if (e.ok && known && Geometry(e)) {
    c.image = e.image;
    c.start = e.start;
    c.pages = PageCount(e.size);
    c.claimed = e.claimed;
    Issue(c, actions, ActionKind::kAuthenticateFlash, 0U);
  } else {
    Unsafe(c, actions);
  }
}

void GoldenAuthenticated(BootContext& c, const BootEvent& e,
                         ActionList& actions) {
  if (e.ok && (e.image == BootImage::kGolden) && Geometry(e)) {
    c.image = BootImage::kGolden;
    c.start = e.start;
    c.pages = PageCount(e.size);
    PageOperation(c, actions, ActionKind::kFlashErase);
  } else {
    Unsafe(c, actions);
  }
}

void ClaimRead(BootContext& c, const BootEvent& e, ActionList& actions) {
  if (!e.ok) {
    Unsafe(c, actions);
    return;
  }
  c.claimed = true;
  c.retries_left = kInstallRetries;
  if (c.verified) {
    Finalize(c, actions);
  } else {
    PageOperation(c, actions, ActionKind::kFlashErase);
  }
}

bool Inspection(BootContext& c, const BootEvent& e, ActionList& actions) {
  const ActionKind op = c.operation;
  if (op == ActionKind::kInspectMetadata) {
    MetadataInspected(c, e, actions);
  } else if (op == ActionKind::kAuthenticateFlash) {
    ImageChecked(c, e, actions);
  } else if (op == ActionKind::kAuthenticateStaged) {
    if (e.ok) {
      c.state = BootState::kInstall;
      if (c.claimed) {
        c.retries_left = kInstallRetries;
        PageOperation(c, actions, ActionKind::kFlashErase);
      } else {
        Issue(c, actions, ActionKind::kClaimWrite, 0U);
      }
    } else {
      Issue(c, actions, ActionKind::kCheckActiveFlash, 0U);
    }
  } else if (op == ActionKind::kCheckActiveFlash) {
    if (e.ok && Geometry(e)) {
      c.image = e.image;
      Finalize(c, actions);
    } else {
      Issue(c, actions, ActionKind::kCheckGoldenFlash, 0U);
    }
  } else if (op == ActionKind::kCheckGoldenFlash) {
    if (e.ok) {
      c.image = BootImage::kGolden;
      Finalize(c, actions);
    } else {
      Unsafe(c, actions);
    }
  } else if (op == ActionKind::kAuthenticateGolden) {
    GoldenAuthenticated(c, e, actions);
  } else {
    return false;
  }
  return true;
}

bool Installation(BootContext& c, const BootEvent& e, ActionList& actions) {
  const ActionKind op = c.operation;
  if (op == ActionKind::kClaimWrite) {
    if (e.ok) {
      Issue(c, actions, ActionKind::kClaimReadback, 0U);
    } else {
      Unsafe(c, actions);
    }
  } else if (op == ActionKind::kClaimReadback) {
    ClaimRead(c, e, actions);
  } else if ((op == ActionKind::kFlashErase) ||
             (op == ActionKind::kFlashWrite) ||
             (op == ActionKind::kFlashReadback)) {
    if (e.ok) {
      PageWritten(c, actions);
    } else {
      PageFailed(c, e, actions);
    }
  } else {
    return false;
  }
  return true;
}

void RunApp(BootContext& c, const BootEvent& e, ActionList& actions) {
  const bool finalizing = (c.operation == ActionKind::kFinalizeWrite) ||
                          (c.operation == ActionKind::kFinalizeReadback);
  if (!finalizing) {
    if (!e.ok) {
      Hold(c, actions);
    }
    return;
  }
  if (e.ok) {
    if (c.operation == ActionKind::kFinalizeWrite) {
      Issue(c, actions, ActionKind::kFinalizeReadback, 0U);
    } else {
      Prepare(c, actions);
    }
  } else if (e.retryable && (c.retries_left != 0U)) {
    --c.retries_left;
    Issue(c, actions, c.operation, 0U);
  } else {
    Hold(c, actions);
  }
}

void OperationDone(BootContext& c, const BootEvent& e, ActionList& actions) {
  if (c.state == BootState::kRunApp) {
    RunApp(c, e, actions);
    return;
  }
  const bool active = (c.state == BootState::kCheck) ||
                      (c.state == BootState::kInstall) ||
                      (c.state == BootState::kRecovery);
  if (active && (c.operation != ActionKind::kNone)) {
    if (!Inspection(c, e, actions) && !Installation(c, e, actions)) {
      Unsafe(c, actions);
    }
  }
}

}  // namespace

BootContext MakeBootContext() {
  BootContext c{};
  return c;
}

FotaStatus StepBoot(BootContext& context, const BootEvent& event,
                    ActionList& actions) {
  actions.Clear();
  if (static_cast<uint8_t>(event.kind) >
      static_cast<uint8_t>(BootEventKind::kHandoffReady)) {
    return FotaStatus::kInvalidArgument;
  }
  BootContext next = context;
  const bool restart = (event.kind == BootEventKind::kReset) ||
                       ((event.kind == BootEventKind::kInit) &&
                        (next.state == BootState::kCheck) &&
                        (next.operation == ActionKind::kNone));
  if (restart) {
    const uint32_t ticket = next.ticket;
    next = MakeBootContext();
    next.ticket = ticket;
    Issue(next, actions, ActionKind::kInspectMetadata, 0U);
  } else if (event.ticket != next.ticket) {
    actions.Clear();
  } else if ((event.kind == BootEventKind::kHandoffReady) &&
             (next.state == BootState::kRunApp) &&
             (next.operation == ActionKind::kPrepareHandoff)) {
    next.state = BootState::kStopped;
    next.operation = ActionKind::kNone;
    if (!actions.Push(ActionKind::kJumpApp, kAppStart, 0U, 0U)) {
      Hold(next, actions);
    }
  } else if (event.kind == BootEventKind::kOpDone) {
    OperationDone(next, event, actions);
  }
  context = next;
  return FotaStatus::kOk;
}

}  // namespace fota
