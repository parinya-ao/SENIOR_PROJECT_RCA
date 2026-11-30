"""A validated image becomes an approval-bound plan that a Gateway port installs."""

import ast
import hashlib
from collections.abc import Callable
from pathlib import Path

import pytest

from tools.contract.loader import load_contract
from tools.core.errors import FirmwareError
from tools.firmware import deploy
from tools.firmware.deploy import (
    DeployProgress,
    DeployStage,
    DeploymentTarget,
    GatewayPort,
)
from tools.firmware.domain import FirmwareFormat, FirmwareMetadata, ValidatedFirmware
from tools.firmware.service import validate

ROOT = Path(__file__).resolve().parents[2]
CONTRACT = load_contract(ROOT)
START = 0x6000
PAYLOAD = bytes(range(1, 251)) * 3
TARGET = DeploymentTarget(active_version=1, receiver_serial="aa" * 10, gateway_serial="bb" * 10)


def _firmware(version: int = 2) -> ValidatedFirmware:
    metadata = FirmwareMetadata(version, FirmwareFormat.BIN, "AVR128DA28", START)
    return validate(PAYLOAD, metadata, CONTRACT)


class _Port:
    def __init__(self, fail: str | None = None) -> None:
        self.fail = fail
        self.installed: list[int] = []

    def install(
        self,
        plan: deploy.DeploymentPlan,
        firmware: ValidatedFirmware,
        progress: Callable[[DeployProgress], None],
    ) -> str:
        if self.fail:
            raise OSError(self.fail)
        progress(DeployProgress(DeployStage.PROGRAMMING, "gateway"))
        self.installed.append(firmware.metadata.version)
        return "b" * 64


def test_prepare_binds_digest_size_and_serials() -> None:
    """The plan states exactly what will be written and to whom."""
    plan = deploy.prepare(_firmware(), TARGET, CONTRACT)
    assert plan.firmware_sha256 == hashlib.sha256(PAYLOAD).hexdigest()
    assert plan.size == len(PAYLOAD)
    assert (plan.version, plan.receiver_serial, plan.gateway_serial) == (2, "aa" * 10, "bb" * 10)


@pytest.mark.parametrize("active", [2, 3])
def test_prepare_rejects_rollback_and_equal_version(active: int) -> None:
    """Anti-rollback: only a version above the active one is accepted."""
    target = DeploymentTarget(active, "aa" * 10, "bb" * 10)
    with pytest.raises(FirmwareError, match="anti-rollback"):
        deploy.prepare(_firmware(2), target, CONTRACT)


def test_digest_changes_with_any_plan_field() -> None:
    """A changed image or serial invalidates an earlier approval."""
    base = deploy.prepare(_firmware(), TARGET, CONTRACT)
    other_serial = deploy.prepare(_firmware(), DeploymentTarget(1, "aa" * 10, "cc" * 10), CONTRACT)
    assert deploy.plan_digest(base) != deploy.plan_digest(other_serial)
    assert deploy.plan_digest(base) == deploy.plan_digest(
        deploy.prepare(_firmware(), TARGET, CONTRACT)
    )


def test_deploy_requires_matching_approval() -> None:
    """Without the digest of this exact plan nothing is installed."""
    plan = deploy.prepare(_firmware(), TARGET, CONTRACT)
    port = _Port()
    with pytest.raises(PermissionError):
        deploy.deploy(plan, _firmware(), port, "0" * 64, lambda _: None)
    assert port.installed == []


def test_deploy_installs_after_approval_and_reports_progress() -> None:
    """The approved plan reaches the port and the result carries the sender build."""
    plan = deploy.prepare(_firmware(), TARGET, CONTRACT)
    port = _Port()
    seen: list[DeployProgress] = []
    result = deploy.deploy(plan, _firmware(), port, deploy.plan_digest(plan), seen.append)
    assert result.status == "PASS"
    assert result.sender_build_id == "b" * 64
    assert port.installed == [2]
    assert next(item.stage for item in seen) is DeployStage.VALIDATED


def test_deploy_reports_gateway_failure() -> None:
    """A port failure is a FAIL with its reason, never an exception to the caller."""
    plan = deploy.prepare(_firmware(), TARGET, CONTRACT)
    result = deploy.deploy(plan, _firmware(), _Port("flash busy"), deploy.plan_digest(plan), print)
    assert result.status == "FAIL"
    assert result.reason == "flash busy"


def test_deploy_rejects_firmware_that_differs_from_the_plan() -> None:
    """The approved digest binds the bytes, so swapped firmware is refused."""
    plan = deploy.prepare(_firmware(), TARGET, CONTRACT)
    swapped = validate(
        PAYLOAD[:-1] + b"\x00",
        FirmwareMetadata(2, FirmwareFormat.BIN, "AVR128DA28", START),
        CONTRACT,
    )
    with pytest.raises(PermissionError):
        deploy.deploy(plan, swapped, _Port(), deploy.plan_digest(plan), print)


def test_port_protocol_is_satisfied() -> None:
    """The structural port is what the adapter implements."""
    port: GatewayPort = _Port()
    assert callable(port.install)


def test_api_has_no_framework_imports() -> None:
    """The ingestion and deployment API stays framework-free."""
    banned = {"typer", "rich", "serial", "click"}
    for name in ("deploy.py", "service.py", "domain.py"):
        tree = ast.parse((ROOT / "tools/firmware" / name).read_text())
        imported = {
            part.split(".")[0]
            for node in ast.walk(tree)
            for part in (
                [alias.name for alias in node.names]
                if isinstance(node, ast.Import)
                else [node.module or ""]
                if isinstance(node, ast.ImportFrom)
                else []
            )
        }
        assert not imported & banned
