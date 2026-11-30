"""Guard the rail soft-start: no hard switch-on may return to firmware or lab sources."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SOURCES = [
    path
    for base in ("src", "lab/sd_lab/src")
    for path in sorted((ROOT / base).rglob("*"))
    if path.suffix in {".cpp", ".h"}
]
HARD_SWITCHES = (
    "digitalWriteFast(LORA_PIN_SD_ENABLE, LOW)",
    "digitalWrite(LORA_PIN_SD_ENABLE, LOW)",
    "digitalWriteFast(LORA_PIN_ENABLE, LORA_POWER_ACTIVE_LEVEL)",
)
RAMP_INCLUDE = '#include "avr128da28_rail.h"'
SD_RAMP = "RampRailOn(PORTD, PIN6_bm)"
PRODUCTION_SD_PATHS = (
    "src/receiver/app/fota_app.cpp",
    "src/receiver/bootloader/fota_boot_app.cpp",
)


def test_no_hard_rail_switch_on() -> None:
    """A direct write that enables a rail in one step collapses the board supply."""
    assert SOURCES
    offenders = [
        f"{path.relative_to(ROOT)}: {pattern}"
        for path in SOURCES
        for pattern in HARD_SWITCHES
        if pattern in path.read_text()
    ]
    assert offenders == []


def test_production_sd_rail_uses_library_ramp() -> None:
    """Both Receiver roles that power the SD card ramp the SD rail through the library."""
    for relative in PRODUCTION_SD_PATHS:
        text = (ROOT / relative).read_text()
        assert RAMP_INCLUDE in text, relative
        assert SD_RAMP in text, relative
        assert "using avr128da28::RampRailOn;" in text, relative


def test_single_ramp_owner() -> None:
    """The ramp lives only in stable_lib; the old src/shared copy is gone."""
    assert not (ROOT / "src/shared/rail_ramp.h").exists()
    assert [p for p in SOURCES if "fota::RampRailOn" in p.read_text()] == []
