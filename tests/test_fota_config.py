"""Public generator checks reject competing receiver memory contracts."""

from pathlib import Path

import pytest

from tools.config import fota_config


def test_edited_reference_export_is_rejected(tmp_path: Path) -> None:
    """An edited production copy cannot become an independent configuration."""
    target = tmp_path / "config.toml"
    target.write_bytes((fota_config.ROOT / "config/config.toml").read_bytes() + b"# drift\n")
    with pytest.raises(ValueError, match="edited FOTA export"):
        fota_config.load(target)


def test_generator_check_rejects_obsolete_layout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A stale competing header must fail even when current outputs match."""
    root = fota_config.ROOT
    monkeypatch.setattr(fota_config, "ROOT", tmp_path)
    for name in (
        "config/config.toml",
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
