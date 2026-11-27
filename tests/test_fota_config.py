"""Public generator checks reject competing receiver memory contracts."""

from pathlib import Path

import pytest

from tools.config import fota_config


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
    monkeypatch.setattr("sys.argv", ["fota_config", "--check"])
    assert fota_config.main() == 0
    obsolete = tmp_path / "generated/fota_layout/generated/lora_receiver_board.h"
    obsolete.parent.mkdir(parents=True)
    obsolete.write_text("#define LORA_BOOTSIZE_PAGES 32U\n")
    assert fota_config.main() == 1
