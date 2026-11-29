"""Test the FOTA campaign evidence boundary without hardware."""

from argparse import Namespace
from pathlib import Path

import pytest

from tools import fota_hil
from tools.fota_metrics import led_observations


def test_independent_led_edges_capture_idle_tolerance_and_update_jitter(tmp_path: Path) -> None:
    """Measure absolute sensor edge intervals against the configured LED profile."""
    path = tmp_path / "sensor.csv"
    path.write_text(
        "version,phase,edge_ns\n2,idle,10000000\n2,idle,220000000\n"
        "2,update,1000000000\n2,update,1230000000\n"
    )
    got = led_observations(path, 2, 200)
    assert got["idle"]["status"] == "PASS"
    assert got["idle"]["max_deviation_ms"] == 10
    assert got["update"]["max_deviation_ms"] == 30


_MANIFEST = {
    "applications": {},
    "senders": {
        "2": {
            "write_range": [0, 512],
            "files": {"hex": {"sha256": "0" * 64}},
        }
    },
}


def test_dry_run_prints_plan_and_blocks_on_missing_pair_without_probe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Show the dry-run plan on the terminal without opening serial, RF, or programming tools."""
    monkeypatch.setattr(
        fota_hil,
        "verified_artifacts",
        lambda: (_MANIFEST, "test-manifest"),
    )
    monkeypatch.setattr(fota_hil, "hardware_ports", lambda: {"gateway": str(tmp_path / "missing")})
    monkeypatch.chdir(tmp_path)
    seen: list[tuple[str, str, str]] = []
    result = fota_hil._execute(lambda *item: seen.append(item), Namespace(mode="dry-run"))
    assert result == ("BLOCKED", "missing enrolled adapters: gateway")
    assert any(source == "hil-plan" and "test-manifest" in line for source, _, line in seen)
    assert any(line.startswith("Approval digest ") for _, _, line in seen)
    assert list(tmp_path.iterdir()) == []
