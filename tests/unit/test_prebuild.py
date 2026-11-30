"""Pre-build decisions: stale generation fails, and version/behavior select the LED profile."""

import shutil
from pathlib import Path

import pytest

from tools.build.prebuild import plan
from tools.core.errors import ContractError
from tools.generation import service

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize(
    ("environ", "version", "behavior", "interval"),
    [
        ({}, 1, "a", 2000),
        ({"FOTA_VERSION": "0"}, 0, "golden", 0),
        ({"FOTA_VERSION": "2"}, 2, "b", 200),
        ({"FOTA_VERSION": "7", "FOTA_BEHAVIOR": "b"}, 7, "b", 200),
    ],
)
def test_receiver_identity_follows_version_and_behavior(
    environ: dict[str, str], version: int, behavior: str, interval: int
) -> None:
    """Version drives the default behavior; both can be set explicitly."""
    build = plan(ROOT, "receiver", environ)
    assert (build.version, build.behavior, build.led_interval_ms) == (version, behavior, interval)


def test_build_id_depends_on_version_and_is_deterministic() -> None:
    """Different versions never share an id; the same inputs always do."""
    first = plan(ROOT, "receiver", {"FOTA_VERSION": "1"})
    assert first == plan(ROOT, "receiver", {"FOTA_VERSION": "1"})
    assert first.build_id != plan(ROOT, "receiver", {"FOTA_VERSION": "2"}).build_id


@pytest.mark.parametrize(
    "environ", [{"FOTA_VERSION": "x"}, {"FOTA_VERSION": "0", "FOTA_BEHAVIOR": "a"}]
)
def test_invalid_identity_is_rejected(environ: dict[str, str]) -> None:
    """Non-numeric versions and Golden with an A/B behavior fail before compiling."""
    with pytest.raises(ContractError):
        plan(ROOT, "receiver", environ)


def test_stale_generated_files_fail_the_build(tmp_path: Path) -> None:
    """A build must never compile against outdated generated headers."""
    shutil.copytree(ROOT / "config", tmp_path / "config")
    with pytest.raises(ContractError, match="out of date"):
        plan(tmp_path, "receiver", {})


def test_sender_requires_the_embedded_image(tmp_path: Path) -> None:
    """The Sender build identity covers the embedded payload, which must exist first."""
    shutil.copytree(ROOT / "config", tmp_path / "config")
    service.write(tmp_path)
    with pytest.raises(ContractError, match=r"firmware_image\.bin"):
        plan(tmp_path, "sender", {})
    (tmp_path / "generated/firmware_image.bin").write_bytes(b"one")
    first = plan(tmp_path, "sender", {}).build_id
    (tmp_path / "generated/firmware_image.bin").write_bytes(b"two")
    assert plan(tmp_path, "sender", {}).build_id != first
