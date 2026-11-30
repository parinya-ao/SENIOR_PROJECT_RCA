"""The approval digest binds the exact devices, artifacts, write ranges and scenarios."""

from pathlib import Path
from typing import Any

import pytest

from tools import fota_hil
from tools.adapters.avrdude import Snapshot
from tools.contract.loader import load_contract
from tools.firmware.domain import FirmwareFormat, FirmwareMetadata
from tools.firmware.service import validate
from tools.fota_hil import RunRequest
from tools.hil_app import monitor_plan

MANIFEST: dict[str, Any] = {
    "schema_version": 2,
    "boot": {"files": {"hex": {"file": "boot.hex", "sha256": "b" * 64}}},
    "applications": {"1": {"files": {"hex": {"file": "a1.hex", "sha256": "1" * 64}}}},
    "senders": {
        "2": {
            "write_range": [0, 66048],
            "flash_region": [0, 130048],
            "files": {"hex": {"file": "s2.hex", "sha256": "2" * 64}},
        }
    },
}
SERIALS = {"GATEWAY": "aa" * 16, "TRACKER": "bb" * 16}


def plan(**overrides: Any) -> dict[str, Any]:
    """Build a plan with one field varied."""
    arguments: dict[str, Any] = {
        "manifest": MANIFEST,
        "manifest_hash": "m" * 64,
        "serials": SERIALS,
    } | {
        key: overrides[key] for key in ("manifest", "manifest_hash", "serials") if key in overrides
    }
    request = RunRequest(
        overrides.get("scenario_ids", ("E2E-01",)),
        overrides.get("repeat", 1),
        overrides.get("seed", 0),
    )
    return fota_hil.build_plan(
        arguments["manifest"], arguments["manifest_hash"], arguments["serials"], request
    )


def test_plan_names_devices_artifacts_writes_resets_and_rf() -> None:
    """Everything an operator must approve is visible in the plan."""
    content = plan()
    assert content["serials"] == SERIALS
    assert content["manifest_sha256"] == "m" * 64
    assert content["scenarios"] == ["E2E-01"]
    assert content["rf_mhz"] == 915
    assert content["writes"] == [
        {"role": "gateway", "version": 2, "start": 0, "end": 66048, "sha256": "2" * 64}
    ]
    assert content["resets"]
    assert content["rf_operations"]


@pytest.mark.parametrize(
    "change",
    [
        {"manifest_hash": "n" * 64},
        {"serials": {"GATEWAY": "aa" * 16, "TRACKER": "cc" * 16}},
        {"scenario_ids": ("E2E-01", "SMOKE-01")},
        {"repeat": 2},
        {"seed": 7},
    ],
)
def test_any_change_to_the_plan_invalidates_an_earlier_approval(change: dict[str, Any]) -> None:
    """An approval digest is valid only for the exact plan it was computed from."""
    approved = fota_hil.digest(plan())
    with pytest.raises(PermissionError, match="authorization digest"):
        fota_hil.authorize(approved, plan(**change))


def test_changed_artifact_digest_or_write_range_invalidates_approval() -> None:
    """A different image or a wider write range cannot ride an old approval."""
    approved = fota_hil.digest(plan())
    sender = MANIFEST["senders"]["2"]
    other_image = {
        **MANIFEST,
        "senders": {"2": {**sender, "files": {"hex": {"file": "s2.hex", "sha256": "9" * 64}}}},
    }
    wider = {**MANIFEST, "senders": {"2": {**sender, "write_range": [0, 66560]}}}
    for manifest in (other_image, wider):
        with pytest.raises(PermissionError):
            fota_hil.authorize(approved, plan(manifest=manifest))


def test_exact_digest_authorizes_and_missing_approval_does_not() -> None:
    """Only the exact digest passes; None never does."""
    content = plan()
    fota_hil.authorize(fota_hil.digest(content), content)
    with pytest.raises(PermissionError):
        fota_hil.authorize(None, content)


def test_next_target_follows_readback_version() -> None:
    """The campaign starts above the version read back from the board, never from V1."""
    manifest: dict[str, Any] = {"senders": {str(version): {} for version in range(2, 5)}}
    assert list(fota_hil.campaign(manifest)) == [2, 3, 4]
    assert list(fota_hil.campaign(manifest, active=2)) == [3, 4]
    assert list(fota_hil.campaign(manifest, active=4)) == []


def _snapshot(flash: bytes, **fields: bytes) -> Any:
    values = {
        "signature": b"\x1e\x97\x0a",
        "sernum": b"\x01" * 10,
        "flash": flash,
        "eeprom": b"\xff" * 512,
        "fuses": b"\x00" * 10,
        "lock": b"\xff" * 4,
    } | fields
    return Snapshot(**values)


def _external() -> tuple[Any, Any, bytes]:
    contract = load_contract(Path(__file__).resolve().parents[2])
    payload = bytes(range(1, 200)) * 2
    metadata = FirmwareMetadata(5, FirmwareFormat.BIN, "AVR128DA28", 0x6000, "e" * 64)
    firmware = validate(payload, metadata, contract)
    region = contract.receiver.app_region
    boot = b"\x11" * region.start
    return contract, firmware, boot + firmware.image.region_bytes(region)


def test_external_readback_requires_exact_application_and_unchanged_boot() -> None:
    """The installed external image and the untouched BOOT are both proven by readback."""
    contract, firmware, flash = _external()
    baseline = _snapshot(b"\x11" * 0x6000 + b"\xff" * (len(flash) - 0x6000))
    fota_hil.verify_external(_snapshot(flash), baseline, firmware, contract)
    with pytest.raises(ValueError, match="APPCODE"):
        fota_hil.verify_external(_snapshot(flash[:-1] + b"\x00"), baseline, firmware, contract)
    with pytest.raises(ValueError, match="BOOT"):
        fota_hil.verify_external(_snapshot(b"\x22" + flash[1:]), baseline, firmware, contract)
    with pytest.raises(ValueError, match="fuses"):
        fota_hil.verify_external(_snapshot(flash, fuses=b"\x30" * 10), baseline, firmware, contract)


KEY = bytes(range(32))


def test_userrow_actions_write_only_erased_keys_and_reject_foreign_ones() -> None:
    """An erased USERROW is provisioned, a matching one is kept, any other content blocks."""
    erased = b"\xff" * 32
    assert fota_hil.userrow_actions({"gateway": erased, "receiver": KEY}, KEY) == ["gateway"]
    assert fota_hil.userrow_actions({"gateway": KEY, "receiver": KEY}, KEY) == []
    with pytest.raises(ValueError, match="receiver USERROW"):
        fota_hil.userrow_actions({"gateway": erased, "receiver": bytes(32)}, KEY)


def test_monitor_reset_changes_the_approval_digest() -> None:
    """Approving a receive-only attach never authorizes a reset."""
    assert fota_hil.digest(monitor_plan(reset=True)) != fota_hil.digest(monitor_plan())


def test_session_approval_covers_read_only_plans_of_the_enrolled_pair() -> None:
    """One session digest authorizes diagnostics for the enrolled boards and nothing else."""
    pair = {"gateway": "aa" * 16, "receiver": "bb" * 16}
    session = fota_hil.session_plan(pair)
    fota_hil.authorize_session(fota_hil.digest(session), {"writes": []}, pair)
    with pytest.raises(PermissionError):
        fota_hil.authorize_session(fota_hil.digest(session), {"writes": [[0, 512]]}, pair)
    other = {"gateway": "aa" * 16, "receiver": "cc" * 16}
    with pytest.raises(PermissionError):
        fota_hil.authorize_session(fota_hil.digest(session), {"writes": []}, other)


def test_a_plans_own_digest_still_authorizes_it() -> None:
    """A session is an addition to exact-plan approval, not a replacement."""
    plan: dict[str, list[object]] = {"writes": []}
    fota_hil.authorize_session(fota_hil.digest(plan), plan, {"gateway": "aa", "receiver": "bb"})
