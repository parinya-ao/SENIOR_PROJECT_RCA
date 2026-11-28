"""Test the FOTA campaign evidence boundary without hardware."""

from argparse import Namespace
from pathlib import Path

import pytest

from tools import fota_hil
from tools.adapters import proof as rf_proof
from tools.fota_hil import terminal_session, tracker_ready
from tools.fota_metrics import led_observations

BUILD_ID = "a" * 64


def test_gateway_success_must_match_the_started_session() -> None:
    """Reject stale, failed, and ambiguous outcomes."""
    assert terminal_session(["[GATEWAY] FOTA_SUCCESS 00000003"]) is None
    lines = ["[GATEWAY] FOTA_START 00000003", "[GATEWAY] FOTA_SUCCESS 00000002"]
    assert terminal_session(lines) is None
    lines[-1] = "[GATEWAY] FOTA_SUCCESS 00000003"
    assert terminal_session(lines) == 3
    lines.append("[GATEWAY] FOTA_FAILED 00000003")
    assert terminal_session(lines) is None


def test_tracker_requires_ordered_fresh_boot_session_and_readiness() -> None:
    """Runtime identity requires a fresh boot and matching installed session."""
    lines = [
        f"[RECEIVER] FOTA_BOOT {BUILD_ID}",
        "[RECEIVER] FOTA_ACTIVE 00000009",
        f"[RECEIVER] FOTA_READY {BUILD_ID}",
    ]
    assert tracker_ready(lines, BUILD_ID, 9)
    assert not tracker_ready(lines, BUILD_ID, 10)
    assert not tracker_ready(lines[1:], BUILD_ID, 9)
    assert not tracker_ready(lines[::-1], BUILD_ID, 9)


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


def test_dry_run_records_missing_enrolled_pair_without_probe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Write a dry-run plan without opening serial, RF, or programming tools."""
    monkeypatch.setattr(
        fota_hil,
        "_verified_artifacts",
        lambda: ({"applications": {}, "senders": {"2": {}}}, "test-manifest"),
    )
    monkeypatch.setattr(fota_hil, "hardware_ports", lambda: {"gateway": str(tmp_path / "missing")})
    proof = rf_proof.ProofRun(tmp_path / "evidence")
    assert fota_hil._execute(proof, Namespace(mode="dry-run")) == (
        "BLOCKED",
        "missing enrolled adapters: gateway",
    )
    assert (proof.run_dir / "hil-plan.json").is_file()
