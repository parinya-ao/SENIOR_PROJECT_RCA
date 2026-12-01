"""Target fuse bytes use the contract's offsets and derived page counts."""

from pathlib import Path

import pytest

from tools import fota_hil
from tools.generation import protocol as fota_config

ROOT = Path(__file__).resolve().parents[2]


def test_target_fuses_follow_contract_offsets() -> None:
    """Only the CODESIZE and BOOTSIZE offsets change; BOOTSIZE is 48 pages."""
    config = fota_config.load(ROOT / "config/config.toml")
    legacy = bytes(range(16))
    target = fota_hil._target_fuses(legacy, config)
    offsets = config["fuses"]
    assert (offsets["codesize_offset"], offsets["bootsize_offset"]) == (7, 8)
    assert target[7] == 0
    assert target[8] == 0x30
    assert [i for i in range(16) if target[i] != legacy[i]] == [7, 8]


def test_fuse_offsets_are_not_module_constants() -> None:
    """The module must not carry its own copy of the offsets."""
    assert not hasattr(fota_hil, "FUSE_CODESIZE")
    assert not hasattr(fota_hil, "FUSE_BOOTSIZE")


def test_first_provisioning_expects_the_enrolled_fuses() -> None:
    """A virgin Receiver still carries its enrollment fuses; the fuse write is in the plan."""
    config = fota_config.load(ROOT / "config/config.toml")
    enrolled = bytes(range(16))
    assert fota_hil._starting_fuses(enrolled, config, reprovision=False) == enrolled


def test_reprovisioning_expects_the_already_fused_receiver() -> None:
    """After a first provisioning the BOOTSIZE fuse is set; re-provisioning finds exactly that."""
    config = fota_config.load(ROOT / "config/config.toml")
    enrolled = bytes(range(16))
    assert fota_hil._starting_fuses(enrolled, config, reprovision=True) == fota_hil._target_fuses(
        enrolled, config
    )


def test_a_written_journal_is_refused_unless_reprovisioning() -> None:
    """Overwriting an installed journal is a deliberate factory reset, never a side effect."""
    written = b"\x01" + b"\xff" * 15
    fota_hil._require_journal(b"\xff" * 16, reprovision=False)
    fota_hil._require_journal(written, reprovision=True)
    with pytest.raises(ValueError, match="erased"):
        fota_hil._require_journal(written, reprovision=False)
