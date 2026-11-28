"""Public generator checks reject competing receiver memory contracts."""

from pathlib import Path

import pytest

from tools.config import fota_config
from tools.config.validate_lora_ssot import load as load_board


def test_edited_reference_export_is_rejected(tmp_path: Path) -> None:
    """An edited production copy cannot become an independent configuration."""
    target = tmp_path / "config.toml"
    target.write_bytes((fota_config.ROOT / "config/config.toml").read_bytes() + b"# drift\n")
    (tmp_path / "constraint.toml").write_bytes(
        (fota_config.ROOT / "config/constraint.toml").read_bytes()
    )
    with pytest.raises(ValueError, match="edited FOTA export"):
        fota_config.load(target)


def test_gateway_embedded_window_accepts_current_receiver_size() -> None:
    """The retained embedded adapter must hold the linked Receiver application."""
    fota_config.check_image(bytes(75000), fota_config.load(fota_config.ROOT / "config/config.toml"))


def test_device_profile_cannot_override_canonical_geometry(tmp_path: Path) -> None:
    """An independent device memory size must fail instead of shadowing Simulation."""
    target = tmp_path / "lora_system.toml"
    source = (fota_config.ROOT / "config/lora_system.toml").read_text()
    source = source.replace(
        'signature_hex = "1e970a"', 'signature_hex = "1e970a"\nflash_bytes = 262144'
    )
    source = source.replace("flash_bytes = 131072\n", "")
    target.write_text(source)
    for name in ("config.toml", "constraint.toml"):
        (tmp_path / name).write_bytes((fota_config.ROOT / "config" / name).read_bytes())
    with pytest.raises(ValueError, match="canonical geometry"):
        load_board(target)


def test_airtime_budget_covers_the_complete_addressed_frame() -> None:
    """Reject DATA timing that excludes the radio header and encoded packet."""
    config = fota_config.load(fota_config.ROOT / "config/config.toml")
    config["fota"]["timing"]["data_airtime_ms"] = 225
    with pytest.raises(ValueError, match="airtime"):
        fota_config.render(config)


def test_generator_check_rejects_obsolete_layout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A stale competing header must fail even when current outputs match."""
    root = fota_config.ROOT
    monkeypatch.setattr(fota_config, "ROOT", tmp_path)
    for name in (
        "config/config.toml",
        "config/constraint.toml",
        "config/lora_system.toml",
        "include/generated/lora_receiver_board.h",
    ):
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((root / name).read_bytes())
    monkeypatch.setattr("sys.argv", ["fota_config"])
    assert fota_config.main() == 0
    memory = tmp_path / "generated/fota_memory_layout.h"
    assert memory.is_file()
    shared = memory.read_text()
    assert "#define FOTA_BOOT_PAGES 48U" in shared
    assert "#define FOTA_FLASH_BYTES 131072UL" in shared
    for role in ("app", "boot"):
        board = (
            tmp_path / f"generated/fota_layout/{role}/generated/lora_receiver_board.h"
        ).read_text()
        assert '#include "fota_memory_layout.h"' in board
        assert "#define LORA_BOOTSIZE_PAGES FOTA_BOOT_PAGES" in board
        assert "#define LORA_FLASH_BYTES FOTA_FLASH_BYTES" in board
    monkeypatch.setattr("sys.argv", ["fota_config", "--check"])
    assert fota_config.main() == 0
    obsolete = tmp_path / "generated/fota_layout/generated/lora_receiver_board.h"
    obsolete.parent.mkdir(parents=True)
    obsolete.write_text("#define LORA_BOOTSIZE_PAGES 32U\n")
    assert fota_config.main() == 1
