"""Pure evidence oracles: a campaign passes only on a coherent, ordered, current chain."""

from collections.abc import Callable, Mapping
from enum import StrEnum

from tools.device_detection.evidence import DeviceRole
from tools.device_detection.firmware_events import FotaEvent, FotaName

INSTALL = "INSTALL_REQUEST"
Handler = Callable[[FotaEvent], str | None]


class Status(StrEnum):
    """Where the evidence chain stands."""

    PENDING = "PENDING"
    PASSED = "PASSED"
    FAILED = "FAILED"


class RecoveryOutcome(StrEnum):
    """End state after an interrupted or recovered installation."""

    ACTIVE_FROM = "ACTIVE_FROM"
    ACTIVE_TO = "ACTIVE_TO"
    GOLDEN = "GOLDEN"
    HOLD_FOR_UPDI = "HOLD_FOR_UPDI"
    UNSAFE = "UNSAFE"


class _Oracle:
    """Shared bookkeeping: generation filter, board identity check and sticky failure."""

    def __init__(self, generations: Mapping[DeviceRole, int]) -> None:
        self._generations = dict(generations)
        self._handlers: dict[FotaName, Handler] = {}
        self.status = Status.PENDING
        self.reason: str | None = None
        self.last_valid: str | None = None
        self.first_invalid: str | None = None
        self.stale_events = 0

    def _fail(self, event: FotaEvent, reason: str) -> None:
        self.status = Status.FAILED
        self.reason = reason
        self.first_invalid = event.line.text

    def observe(self, event: FotaEvent) -> None:
        """Apply one event; events of other connections are counted and ignored."""
        expected = self._generations.get(event.line.role)
        if expected is None or self.status is Status.FAILED:
            return
        if event.line.generation != expected:
            self.stale_events += 1
            return
        if event.origin is not event.line.role:
            self._fail(event, f"{event.origin} output arrived from the {event.line.role} board")
            return
        if event.name is FotaName.MALFORMED:
            self._fail(event, "malformed firmware event")
            return
        handler = self._handlers.get(event.name)
        problem = handler(event) if handler else None
        if problem:
            self._fail(event, problem)
            return
        if handler:
            self.last_valid = event.line.text
        self._settle()

    def _settle(self) -> None:
        raise NotImplementedError


class TransferOracle(_Oracle):
    """One campaign: START, INSTALL_REQUEST, SUCCESS and the receiver's boot into the new build."""

    def __init__(self, to_build: str, sender_generation: int, receiver_generation: int) -> None:
        """Expect the campaign to end on ``to_build`` within the given capture generations."""
        super().__init__(
            {DeviceRole.GATEWAY: sender_generation, DeviceRole.TRACKER: receiver_generation}
        )
        self.to_build = to_build
        self.session: int | None = None
        self._seen: set[str] = set()
        self._handlers = {
            FotaName.START: self._start,
            FotaName.INSTALL_REQUEST: self._install,
            FotaName.SUCCESS: self._success,
            FotaName.FAILED: self._firmware_failed,
            FotaName.BLOCKED: self._firmware_failed,
            FotaName.BOOT: self._boot,
            FotaName.ACTIVE: self._active,
            FotaName.READY: self._ready,
            FotaName.INIT_FAILED: self._firmware_failed,
        }

    def _once(self, step: str, requires: str | None = None) -> str | None:
        if step in self._seen:
            return f"duplicate {step}"
        if requires is not None and requires not in self._seen:
            return f"{step} before {requires}"
        self._seen.add(step)
        return None

    def _start(self, event: FotaEvent) -> str | None:
        problem = self._once("START")
        self.session = event.session if problem is None else self.session
        return problem

    def _install(self, _: FotaEvent) -> str | None:
        return self._once(INSTALL, "START")

    def _success(self, event: FotaEvent) -> str | None:
        problem = self._once("SUCCESS", INSTALL)
        if problem is None and event.session != self.session:
            return f"SUCCESS session {event.session} differs from started session {self.session}"
        return problem

    def _firmware_failed(self, event: FotaEvent) -> str | None:
        return f"firmware reported {event.name.value}"

    def _boot(self, event: FotaEvent) -> str | None:
        if INSTALL not in self._seen:
            return "receiver reset before the install request"
        if event.build_id != self.to_build:
            return "receiver booted an unexpected build"
        return self._once("BOOT")

    def _active(self, event: FotaEvent) -> str | None:
        problem = self._once("ACTIVE", "BOOT")
        if problem is None and event.session != self.session:
            return f"receiver active session {event.session} differs from {self.session}"
        return problem

    def _ready(self, event: FotaEvent) -> str | None:
        if event.origin is DeviceRole.GATEWAY:
            return None
        if event.build_id != self.to_build:
            return "receiver reported ready on an unexpected build"
        return self._once("READY", "ACTIVE")

    def _settle(self) -> None:
        if {"SUCCESS", "READY"} <= self._seen:
            self.status = Status.PASSED


class BootOracle(_Oracle):
    """One receiver boot: BOOT, ACTIVE session and READY for the expected build."""

    def __init__(self, build_id: str, session: int | None, generation: int) -> None:
        """Expect ``build_id`` to boot in ``generation``; ``session`` None accepts any."""
        super().__init__({DeviceRole.TRACKER: generation})
        self.build_id = build_id
        self.session = session
        self._seen: list[str] = []
        self._handlers = {
            FotaName.BOOT: self._boot,
            FotaName.ACTIVE: self._active,
            FotaName.READY: self._ready,
            FotaName.INIT_FAILED: self._init_failed,
        }

    def _step(self, step: str, previous: str | None) -> str | None:
        expected_previous = self._seen[-1] if self._seen else None
        if step in self._seen or expected_previous != previous:
            return f"{step} out of order"
        self._seen.append(step)
        return None

    def _boot(self, event: FotaEvent) -> str | None:
        if event.build_id != self.build_id:
            return "receiver booted an unexpected build"
        return self._step("BOOT", None)

    def _active(self, event: FotaEvent) -> str | None:
        if self.session is not None and event.session != self.session:
            return f"receiver active session {event.session} differs from {self.session}"
        return self._step("ACTIVE", "BOOT")

    def _ready(self, event: FotaEvent) -> str | None:
        if event.build_id != self.build_id:
            return "receiver reported ready on an unexpected build"
        return self._step("READY", "ACTIVE")

    def _init_failed(self, _: FotaEvent) -> str | None:
        return "receiver initialisation failed"

    def _settle(self) -> None:
        if self._seen == ["BOOT", "ACTIVE", "READY"]:
            self.status = Status.PASSED


def recovery_outcome(
    readback: bytes,
    images: Mapping[int, bytes],
    booted_version: int | None,
    from_version: int,
    to_version: int,
) -> RecoveryOutcome:
    """Classify the installed state; the boot must agree with the flash readback."""
    installed = next((version for version, image in images.items() if image == readback), None)
    if installed is None:
        return RecoveryOutcome.UNSAFE
    if booted_version is None:
        return RecoveryOutcome.HOLD_FOR_UPDI
    if booted_version != installed:
        return RecoveryOutcome.UNSAFE
    if installed == 0:
        return RecoveryOutcome.GOLDEN
    return {
        from_version: RecoveryOutcome.ACTIVE_FROM,
        to_version: RecoveryOutcome.ACTIVE_TO,
    }.get(installed, RecoveryOutcome.UNSAFE)
