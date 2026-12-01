"""Generation: one contract produces every generated file, and drift is detected."""

import shutil
from pathlib import Path

import pytest

from tools.core.errors import ContractError
from tools.generation import application, protocol, service

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def project(tmp_path: Path) -> Path:
    """A throwaway project root holding only the exported contract."""
    (tmp_path / "config").mkdir()
    for name in ("config.toml", "constraint.toml"):
        shutil.copy(ROOT / "config" / name, tmp_path / "config" / name)
    return tmp_path


def test_repository_generated_files_are_current() -> None:
    """Checked-in generated files equal what the contract renders."""
    assert service.drift(ROOT) == []


def test_edited_export_is_rejected(project: Path) -> None:
    """An edited production copy cannot become an independent configuration."""
    config = project / "config/config.toml"
    config.write_bytes(config.read_bytes() + b"# drift\n")
    with pytest.raises(ContractError, match="edited"):
        service.render_all(project)


def test_write_is_idempotent_and_detects_drift(project: Path) -> None:
    """A second write changes nothing; any stale, missing or stray file is reported."""
    assert len(service.write(project)) == 4
    assert service.write(project) == []
    assert service.drift(project) == []
    stale = project / "generated/board_config.h"
    stale.write_text("// edited\n")
    (project / "generated/lora_system.h").write_text("")
    assert service.drift(project) == [
        "stale: generated/board_config.h",
        "unexpected: generated/lora_system.h",
    ]


def test_airtime_budget_covers_the_complete_addressed_frame() -> None:
    """Reject DATA timing that excludes the radio header and encoded packet."""
    config = protocol.load(ROOT / "config/config.toml")
    config["fota"]["timing"]["data_airtime_ms"] = 225
    with pytest.raises(ValueError, match="airtime"):
        protocol.render(config)


def test_board_pins_and_policy_reach_the_generated_headers() -> None:
    """Role pins come from the contract; policy and current limit reach the protocol header."""
    board = (ROOT / "generated/board_config.h").read_text()
    assert "#define LORA_PIN_CS PIN_PD0" in board
    assert "#define LORA_PIN_CS PIN_PC3" in board
    assert "#define LORA_BOOTSIZE_PAGES 48U" in board
    gateway = board.split("#elif defined(LORA_ROLE_RECEIVER)")[0]
    assert "#define LORA_PIN_LED1 PIN_PA5" in gateway
    assert "#define LORA_PIN_LED2 PIN_PA4" in gateway
    receiver = board.split("#elif defined(LORA_ROLE_RECEIVER)")[1]
    assert "#define LORA_PIN_LED1 PIN_PA6" in receiver
    assert "#define LORA_PIN_LED2 PIN_PA5" in receiver
    constants = (ROOT / "generated/protocol_constants.h").read_text()
    assert "kPolicyAntiRollback = true" in constants
    assert "kRadioCurrentLimitMa = 200U" in constants


@pytest.mark.parametrize(
    ("version", "behavior", "interval"),
    [(0, "golden", 0), (1, "a", 2000), (2, "b", 200), (3, "a", 2000), (11, "a", 2000)],
)
def test_behavior_alternates_independently_of_version(
    version: int, behavior: str, interval: int
) -> None:
    """Versions count up by one; only parity picks the LED behavior."""
    name = application.GOLDEN if version == 0 else application.behavior_for(version)
    assert (name, application.led_interval_ms(2000, 200, version, name)) == (behavior, interval)


@pytest.mark.parametrize(
    ("version", "behavior"), [(0, "a"), (1, "golden"), (2, "c"), (-1, "a"), (2**32, "a")]
)
def test_invalid_version_behavior_pairs_are_rejected(version: int, behavior: str) -> None:
    """Golden has no A/B behavior; normal versions have no Golden behavior."""
    with pytest.raises(ContractError):
        application.led_interval_ms(2000, 200, version, behavior)
