"""The streaming Sender command through its offline entry point."""

import subprocess
import sys

import pytest
from pathlib import Path

SPARSE = ":0260000001029B\n:016004000398\n:00000001FF\n"


def _send(tmp_path: Path, source: str, *options: str) -> subprocess.CompletedProcess[str]:
    image = tmp_path / "small.hex"
    image.write_text(source)
    return subprocess.run(  # noqa: S603
        [sys.executable, "-m", "tools.sender", "send", str(image), "--version", "7", *options],
        capture_output=True,
        text=True,
        check=False,
    )


def test_sparse_hex_dry_run(tmp_path: Path) -> None:
    """Report the normalized image and approval without opening hardware."""
    result = _send(tmp_path, SPARSE)
    assert result.returncode == 0, result.stderr
    assert "origin=0x6000 size=5 pages=1" in result.stdout
    assert "crc32=E5FE8E03" in result.stdout
    assert (
        "sha256=09f4b5b4fca12993f4828cc5d814fcef8d4de53df1e19596d2167a57570ce09c" in result.stdout
    )
    assert "approval=" in result.stdout


@pytest.mark.parametrize(
    ("source", "reason"),
    [
        (SPARSE.replace("0102", "0103"), "length/checksum"),
        (
            SPARSE.replace(":00000001FF", ":020000040002F8\n:0100000000FF\n:00000001FF"),
            "outside the application region",
        ),
        ("\n" * 400_000, "firmware source size exceeds"),
    ],
)
def test_invalid_hex_is_refused(tmp_path: Path, source: str, reason: str) -> None:
    """Reject invalid input before any transport is needed."""
    result = _send(tmp_path, source)
    assert result.returncode == 1
    assert reason in result.stderr


def test_mismatched_approval_is_refused_before_transport(tmp_path: Path) -> None:
    """Reject an approval that names a different plan."""
    result = _send(tmp_path, SPARSE, "--approve", "wrong")
    assert result.returncode == 1
    assert "approval does not match" in result.stderr


def test_native_simulation_installs_the_streamed_hex(tmp_path: Path) -> None:
    """Exercise the CLI, UART, native Receiver staging, and bootloader."""
    result = _send(tmp_path, SPARSE, "--simulate")
    assert result.returncode == 0, result.stderr
    assert "SIMULATED installation verified" in result.stdout
    assert "SIMULATED durable_bytes=5" in result.stdout


@pytest.mark.parametrize(
    ("fault", "code", "evidence"),
    [
        ("lost-ack", 0, "durable_bytes=5 retries=1"),
        ("uart-disconnect", 1, "monitor disconnected"),
        ("sd-write", 1, "page receiver-authenticated-error"),
        ("boot-interruption", 1, "install receiver-authenticated-error"),
        ("lost-install-result", 0, "wait-result outcome-unknown"),
    ],
)
def test_native_faults(tmp_path: Path, fault: str, code: int, evidence: str) -> None:
    """Keep durable evidence and terminal verification distinct under each fault."""
    result = _send(tmp_path, SPARSE, "--simulate", "--fault", fault)
    assert result.returncode == code, result.stdout + result.stderr
    assert evidence in result.stdout
    assert all(line.startswith("SIMULATED ") for line in result.stdout.splitlines())
    assert result.stdout.count("durable_bytes=5") <= 1
    assert ("installation verified" in result.stdout) == (code == 0)
    if fault == "lost-install-result":
        assert result.stdout.count("START accepted (provisional) session=00000001") == 1
        assert result.stdout.count("INSTALL pending session=00000001") == 2
        assert "installation verified session=00000001" in result.stdout


def test_native_simulation_streams_the_full_receiver_region(tmp_path: Path) -> None:
    """Update an image larger than the Gateway's embedded Flash window."""
    source = ":0260000001029B\n:020000040001F9\n:01FFFF0003FE\n:00000001FF\n"
    result = _send(tmp_path, source, "--simulate")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "size=106496 pages=208" in result.stdout
    assert "SIMULATED durable_bytes=106496" in result.stdout
    assert "SIMULATED installation verified" in result.stdout
