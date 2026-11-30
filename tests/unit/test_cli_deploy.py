"""The firmware and deploy commands validate host-side and refuse before touching hardware."""

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from tools import fota_hil
from tools.cli import app

ROOT = Path(__file__).resolve().parents[2]
BUILT = ROOT / "artifacts/fota"
RUNNER = CliRunner()
needs_artifacts = pytest.mark.skipif(
    not (BUILT / "receiver-v3.bin").exists(), reason="artifact set not built"
)


@needs_artifacts
def test_validate_hex_and_bin_report_the_same_image() -> None:
    """The same build in either container yields one digest."""
    hex_run = RUNNER.invoke(
        app, ["firmware", "validate", str(BUILT / "receiver-v3.hex"), "--version", "3"]
    )
    bin_run = RUNNER.invoke(
        app,
        [
            "firmware",
            "validate",
            str(BUILT / "receiver-v3.bin"),
            "--version",
            "3",
            "--base",
            "0x6000",
        ],
    )
    assert hex_run.exit_code == bin_run.exit_code == 0
    assert json.loads(hex_run.output)["sha256"] == json.loads(bin_run.output)["sha256"]


@needs_artifacts
def test_validate_refuses_a_binary_at_the_wrong_base() -> None:
    """A BIN is never relocated."""
    run = RUNNER.invoke(
        app,
        [
            "firmware",
            "validate",
            str(BUILT / "receiver-v3.bin"),
            "--version",
            "3",
            "--base",
            "0x6200",
        ],
    )
    assert run.exit_code == 2


@needs_artifacts
def test_deploy_prints_a_digest_and_writes_nothing_without_approval() -> None:
    """Planning needs no approval and no hardware."""
    run = RUNNER.invoke(
        app,
        [
            "hil",
            "deploy",
            str(BUILT / "receiver-v3.hex"),
            "--version",
            "3",
            "--active-version",
            "2",
            "--build-id",
            "a" * 64,
        ],
    )
    assert run.exit_code == 2
    assert "Approval digest" in run.output


@needs_artifacts
def test_deploy_refuses_a_wrong_approval_before_any_hardware_access() -> None:
    """A digest of another plan authorizes nothing."""
    run = RUNNER.invoke(
        app,
        [
            "hil",
            "deploy",
            str(BUILT / "receiver-v3.hex"),
            "--version",
            "3",
            "--active-version",
            "2",
            "--approval",
            "0" * 64,
            "--build-id",
            "a" * 64,
        ],
    )
    assert run.exit_code == 2
    assert "approval does not match" in run.output


@needs_artifacts
def test_deploy_refuses_a_rollback_at_planning_time() -> None:
    """Anti-rollback is checked before any digest is offered."""
    run = RUNNER.invoke(
        app,
        [
            "hil",
            "deploy",
            str(BUILT / "receiver-v2.hex"),
            "--version",
            "2",
            "--active-version",
            "3",
        ],
    )
    assert run.exit_code == 2
    assert "anti-rollback" in run.output


@needs_artifacts
def test_campaign_plan_digest_matches_the_run_authorization() -> None:
    """The digest printed by plan is the one run accepts for the same scenarios."""
    manifest, manifest_hash = fota_hil.verified_artifacts()
    expected = fota_hil.digest(fota_hil.hil_plan(manifest, manifest_hash, ("E2E-01",)))
    run = RUNNER.invoke(app, ["hil", "plan", "--case", "happy_path"])
    assert f"Approval digest {expected}" in run.output
