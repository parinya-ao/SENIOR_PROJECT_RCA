"""Turn a validated image into an approval-bound plan and hand it to a Gateway port."""

import hashlib
import json
from collections.abc import Callable
from dataclasses import asdict, dataclass
from enum import StrEnum
from typing import Protocol

from tools.contract.schema import Contract
from tools.core.errors import FirmwareError
from tools.firmware.domain import ValidatedFirmware


class DeployStage(StrEnum):
    """Observable steps of one deployment."""

    VALIDATED = "validated"
    BUILDING = "building"
    LINKED_PAYLOAD_VERIFIED = "linked-payload-verified"
    PROGRAMMING = "programming"
    READBACK_VERIFIED = "readback-verified"


class DeployStatus(StrEnum):
    """Outcome of a deployment."""

    PASSED = "PASS"
    FAIL = "FAIL"


@dataclass(frozen=True)
class DeployProgress:
    """One progress report from the port."""

    stage: DeployStage
    detail: str


@dataclass(frozen=True)
class DeploymentTarget:
    """The installed state and boards a deployment is bound to."""

    active_version: int
    receiver_serial: str
    gateway_serial: str


@dataclass(frozen=True)
class DeploymentPlan:
    """Every fact an approval covers; any change alters the digest."""

    firmware_sha256: str
    size: int
    crc32: int
    version: int
    mcu: str
    active_version: int
    receiver_serial: str
    gateway_serial: str
    gateway_flash: tuple[int, int]


@dataclass(frozen=True)
class DeploymentResult:
    """Verdict, the plan that was approved and the Sender build that carried it."""

    status: DeployStatus
    plan_digest: str
    sender_build_id: str | None
    reason: str | None


class GatewayPort(Protocol):
    """Installs an approved image on the Gateway; a future runtime transport fits here."""

    def install(
        self,
        plan: DeploymentPlan,
        firmware: ValidatedFirmware,
        progress: Callable[[DeployProgress], None],
    ) -> str:
        """Return the Sender build id after the image is programmed and read back."""
        ...


def plan_digest(plan: DeploymentPlan) -> str:
    """Hash the canonical plan content that an approval must name."""
    record = json.dumps(asdict(plan), sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(record.encode()).hexdigest()


def prepare(
    firmware: ValidatedFirmware, target: DeploymentTarget, contract: Contract
) -> DeploymentPlan:
    """Bind ``firmware`` to ``target``; reject a version that does not exceed the active one."""
    version = firmware.metadata.version
    if contract.anti_rollback and version <= target.active_version:
        msg = f"anti-rollback: version {version} does not exceed active {target.active_version}"
        raise FirmwareError(msg)
    image = firmware.image
    window = contract.gateway.image_source
    if window is None:
        msg = "gateway contract has no embedded image window"
        raise FirmwareError(msg)
    return DeploymentPlan(
        firmware_sha256=image.sha256,
        size=image.size,
        crc32=image.crc32,
        version=version,
        mcu=firmware.metadata.mcu,
        active_version=target.active_version,
        receiver_serial=target.receiver_serial,
        gateway_serial=target.gateway_serial,
        gateway_flash=(window.start, window.end),
    )


def require_approval(
    plan: DeploymentPlan, firmware: ValidatedFirmware, approval: str | None
) -> None:
    """Raise PermissionError unless ``approval`` names this plan and the bytes still match it."""
    if approval != plan_digest(plan) or firmware.image.sha256 != plan.firmware_sha256:
        msg = "approval does not match this deployment plan and firmware"
        raise PermissionError(msg)


def deploy(
    plan: DeploymentPlan,
    firmware: ValidatedFirmware,
    gateway: GatewayPort,
    approval: str | None,
    progress: Callable[[DeployProgress], None],
) -> DeploymentResult:
    """Install after the approval names this plan and the bytes still match it."""
    require_approval(plan, firmware, approval)
    digest = plan_digest(plan)
    progress(DeployProgress(DeployStage.VALIDATED, f"version {plan.version} sha256 {digest[:12]}"))
    try:
        build_id = gateway.install(plan, firmware, progress)
    except (OSError, ValueError, FirmwareError) as exc:
        return DeploymentResult(DeployStatus.FAIL, digest, None, str(exc))
    return DeploymentResult(DeployStatus.PASSED, digest, build_id, None)
