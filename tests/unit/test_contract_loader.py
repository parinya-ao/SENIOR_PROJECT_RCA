"""The typed contract is derived only from the two exported canonical files."""

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tools.contract.loader import load_contract
from tools.core.errors import ContractError

ROOT = Path(__file__).resolve().parents[2]


def _copy(tmp_path: Path) -> Path:
    for name in ("config.toml", "constraint.toml"):
        (tmp_path / "config").mkdir(exist_ok=True)
        shutil.copy(ROOT / "config" / name, tmp_path / "config" / name)
    return tmp_path


def test_receiver_derived_geometry() -> None:
    """Receiver memory derives from 48 boot pages of 512 bytes in 128 KiB Flash."""
    receiver = load_contract(ROOT).receiver
    assert receiver.boot_region is not None
    assert (receiver.boot_region.start, receiver.boot_region.end) == (0, 24576)
    assert (receiver.app_region.start, receiver.app_region.end) == (0x6000, 0x20000)
    assert receiver.app_region.size == 106496
    assert (receiver.bootsize_fuse, receiver.codesize_fuse) == (0x30, 0x00)
    assert receiver.has_sd
    assert receiver.has_bootloader
    assert receiver.image_source is None


def test_gateway_has_no_bootloader_or_sd_and_own_capacity() -> None:
    """Gateway image source is its own embedded window, not the Receiver app window."""
    gateway = load_contract(ROOT).gateway
    assert gateway.boot_region is None
    assert not gateway.has_sd
    assert not gateway.has_bootloader
    assert gateway.image_source is not None
    assert (gateway.image_source.start, gateway.image_source.end) == (0xC800, 0x1FC00)
    assert gateway.image_source.size == 78848


def test_led_intervals_and_fuse_offsets() -> None:
    """LED profile intervals and fuse offsets come from the contract."""
    contract = load_contract(ROOT)
    assert (contract.led_slow_ms, contract.led_fast_ms) == (2000, 200)
    assert (contract.fuses.codesize_offset, contract.fuses.bootsize_offset) == (7, 8)
    assert contract.sd.sector_bytes == 512
    assert contract.sd.raw_partition_type == 0xDA
    assert contract.geometry.page_bytes == 512


def test_edited_export_rejected(tmp_path: Path) -> None:
    """Any byte edit invalidates the shared fingerprint."""
    root = _copy(tmp_path)
    path = root / "config/constraint.toml"
    path.write_bytes(path.read_bytes() + b"# drift\n")
    with pytest.raises(ContractError, match="edited"):
        load_contract(root)


def test_missing_export_header_rejected(tmp_path: Path) -> None:
    """A hand-written file without the export header is not canonical."""
    root = _copy(tmp_path)
    (root / "config/config.toml").write_text("[protocol]\nversion = 1\n")
    with pytest.raises(ContractError, match="exported"):
        load_contract(root)


def test_contract_is_stdlib_only() -> None:
    """PlatformIO and system python3 import the contract without third-party packages."""
    code = (
        f"import sys; sys.path.insert(0, {str(ROOT)!r}); import tools.contract.loader; "
        "bad = [n for n in sys.modules if n.split('.')[0] in "
        "('pydantic','typer','serial','cryptography','intelhex')]; "
        "raise SystemExit(1 if bad else 0)"
    )
    assert subprocess.run([sys.executable, "-I", "-c", code], check=False).returncode == 0  # noqa: S603 -- fixed argv


def test_receiver_power_is_rendered_only_for_receiver() -> None:
    """The Receiver power profile is required and exported into the board header."""
    from tools.generation.board import render_board  # noqa: PLC0415

    board = render_board(load_contract(ROOT))
    sender, receiver = board.split("#elif defined(LORA_ROLE_RECEIVER)")
    assert "kPower" not in sender
    assert "inline constexpr bool kPowerLoRa = false;" in receiver
    assert "inline constexpr bool kPowerSd = true;" in receiver
    assert "inline constexpr bool kPowerGnss = false;" in receiver
