"""Gateway deployment adapter: embed an approved image in the Sender and program it page-scoped."""

import tempfile
from dataclasses import replace
from collections.abc import Callable
from pathlib import Path
from typing import Any

from tools.adapters.commands import ROOT, Emit
from tools.contract.loader import load_contract
from tools.firmware.artifacts import Session, build_sender, toolchain_objdump
from tools.firmware.deploy import (
    DeploymentPlan,
    DeploymentResult,
    DeployProgress,
    DeployStage,
    DeployStatus,
    deploy,
    require_approval,
)
from tools.firmware.domain import ValidatedFirmware
from tools.fota_hil import external_baseline, gateway_program, install_external
from tools.generation.image import BINARY, HEADER

Build = Callable[[Session, int, bytes], dict[str, Any]]
Program = Callable[[Emit, dict[str, Any], int, Path], None]


class EmbeddedImageGateway:
    """Builds a Sender whose embedded image is the firmware, then programs the Gateway."""

    def __init__(
        self,
        emit: Emit,
        generated: Path = ROOT / "generated",
        build: Build = build_sender,
        program: Program = gateway_program,
    ) -> None:
        """Bind the output sink, the generated folder and the build and program steps."""
        self.emit = emit
        self.generated = generated
        self.build = build
        self.program = program

    def _build_restoring(self, session: Session, version: int, binary: bytes) -> dict[str, Any]:
        saved = {name: (self.generated / name).read_bytes() for name in (BINARY, HEADER)}
        try:
            return self.build(session, version, binary)
        finally:
            for name, data in saved.items():
                (self.generated / name).write_bytes(data)

    def install(
        self,
        plan: DeploymentPlan,
        firmware: ValidatedFirmware,
        progress: Callable[[DeployProgress], None],
    ) -> str:
        """Return the Sender build id after programming and readback verification."""
        contract = load_contract(ROOT)
        with tempfile.TemporaryDirectory() as folder_name, tempfile.TemporaryDirectory() as work:
            folder = Path(folder_name)
            session = Session(folder, Path(work), toolchain_objdump(), contract)
            progress(DeployProgress(DeployStage.BUILDING, f"sender v{plan.version}"))
            row = self._build_restoring(session, plan.version, firmware.image.programming_bytes)
            progress(DeployProgress(DeployStage.LINKED_PAYLOAD_VERIFIED, plan.firmware_sha256))
            progress(DeployProgress(DeployStage.PROGRAMMING, f"gateway {plan.gateway_serial}"))
            self.program(self.emit, row, plan.version, folder)
            progress(DeployProgress(DeployStage.READBACK_VERIFIED, plan.firmware_sha256))
        return str(row["build_id"])


def deploy_external(
    emit: Emit,
    firmware: ValidatedFirmware,
    plan: DeploymentPlan,
    approval: str | None,
    progress: Callable[[DeployProgress], None],
) -> DeploymentResult:
    """Approve, prove the starting state, program the Gateway, transfer over RF and read back."""
    require_approval(plan, firmware, approval)
    context = external_baseline(emit, plan.active_version)
    result = deploy(plan, firmware, EmbeddedImageGateway(emit), approval, progress)
    if result.status is not DeployStatus.PASSED or result.sender_build_id is None:
        return result
    try:
        install_external(emit, firmware, result.sender_build_id, context)
    except (OSError, ValueError, TimeoutError) as exc:
        return replace(result, status=DeployStatus.FAIL, reason=str(exc))
    return result
