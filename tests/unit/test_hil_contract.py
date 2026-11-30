"""The HIL tooling consumes the canonical contract and the real artifact manifest schema."""

import hashlib
import json
from pathlib import Path

import pytest

from tools import fota_hil
from tools.contract.loader import load_contract
from tools.device_detection import firmware_events
from tools.firmware import artifacts

ROOT = Path(__file__).resolve().parents[2]
ACTION_KIND_COUNT = 54


def test_contract_facts() -> None:
    """Contract values the HIL depends on match the canonical numbers."""
    contract = load_contract(ROOT)
    receiver, gateway = contract.receiver, contract.gateway
    assert (contract.geometry.flash_bytes, contract.geometry.page_bytes) == (131072, 512)
    assert receiver.boot_region is not None
    assert receiver.boot_region.size == 24576
    assert contract.geometry.pages(receiver.boot_region.size) == 48
    assert (receiver.app_region.start, receiver.app_region.end) == (0x6000, 0x20000)
    assert contract.geometry.pages(receiver.app_region.size) == 208
    assert (receiver.bootsize_fuse, receiver.codesize_fuse) == (0x30, 0x00)
    assert gateway.image_source is not None
    assert (gateway.image_source.start, gateway.image_source.end) == (0xC800, 0x1FC00)
    assert gateway.image_source.size == 78848
    assert contract.anti_rollback is True
    protocol = contract.raw_config["protocol"]
    assert isinstance(protocol, dict)
    assert (protocol["chunk_size"], protocol["window_size"]) == (128, 1)
    assert protocol["authentication"]["algorithm"] == "HMAC-SHA256"
    eeprom = contract.raw_config["eeprom"]
    assert isinstance(eeprom, dict)
    assert eeprom["journal_slots"] == 2


def _manifest(folder: Path, schema: int) -> bytes:
    payload = b"boot image"
    (folder / "boot.hex").write_bytes(payload)
    row = {"files": {"hex": {"file": "boot.hex", "sha256": hashlib.sha256(payload).hexdigest()}}}
    manifest = {"schema_version": schema, "applications": {}, "senders": {}, "boot": row}
    data = json.dumps(manifest).encode()
    (folder / "manifest.json").write_bytes(data)
    return data


def test_manifest_schema_matches_what_build_writes(tmp_path: Path) -> None:
    """The HIL accepts exactly the schema version the artifact build publishes."""
    data = _manifest(tmp_path, artifacts.MANIFEST_SCHEMA)
    _, manifest_sha = fota_hil.verified_artifacts(tmp_path)
    assert manifest_sha == hashlib.sha256(data).hexdigest()


def test_unknown_manifest_schema_rejected(tmp_path: Path) -> None:
    """An unsupported schema stops the run before any artifact is trusted."""
    _manifest(tmp_path, artifacts.MANIFEST_SCHEMA + 1)
    with pytest.raises(ValueError, match="unsupported FOTA artifact manifest"):
        fota_hil.verified_artifacts(tmp_path)


def test_changed_artifact_byte_rejected(tmp_path: Path) -> None:
    """A single changed artifact byte invalidates the manifest."""
    _manifest(tmp_path, artifacts.MANIFEST_SCHEMA)
    (tmp_path / "boot.hex").write_bytes(b"boot imagE")
    with pytest.raises(ValueError, match="artifact mismatch"):
        fota_hil.verified_artifacts(tmp_path)


def test_action_kind_table_matches_model_header() -> None:
    """Action ordinals in the diagnostic log come from the firmware enum, not a copy."""
    kinds = firmware_events.action_kinds()
    assert len(kinds) == ACTION_KIND_COUNT
    assert (kinds[0], kinds[3], kinds[-1]) == ("kNone", "kSendRound", "kCheckActiveFlash")
