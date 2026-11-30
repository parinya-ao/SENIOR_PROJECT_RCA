"""Snapshots come from avrdude stdout, identify the enrolled device and leave no files."""

import dataclasses
import stat
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from tools.adapters import avrdude
from tools.adapters.commands import CommandResult

FakeFactory = Callable[..., None]
RECEIVER_SERIAL = bytes.fromhex("42032240221092150158013400000000")
ENROLLED_FUSES = bytes.fromhex("0000f0ffffd2f80000ffffffffffffff")
UNLOCKED = bytes.fromhex("5cc5c55c")
FAKE = """#!{python}
import sys
args = sys.argv[1:]
baud = int(args[args.index("-b") + 1])
print("baud=" + str(baud), file=sys.stderr)
if baud == 115200 and {fail_fast_baud}:
    sys.exit(1)
memory = {{
    "signature": bytes.fromhex("1e970a"),
    "sernum": bytes.fromhex("{serial}"),
    "flash": bytes(range(256)) * 512,
    "eeprom": b"\\xff" * 512,
    "fuses": bytes.fromhex("{fuses}"),
    "lock": bytes.fromhex("{lock}"),
}}
out = sys.stdout.buffer
for position, item in enumerate(args):
    if item == "-U":
        out.write(memory[args[position + 1].split(":")[0]][: {limit}])
out.flush()
"""


@pytest.fixture
def fake_avrdude(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FakeFactory:
    """Install a fake avrdude whose answers each test chooses."""

    def install(**overrides: object) -> None:
        settings = {
            "python": sys.executable,
            "serial": RECEIVER_SERIAL.hex(),
            "fuses": ENROLLED_FUSES.hex(),
            "lock": UNLOCKED.hex(),
            "fail_fast_baud": False,
            "limit": 10**9,
        } | overrides
        script = tmp_path / "avrdude"
        script.write_text(FAKE.format(**settings))
        script.chmod(script.stat().st_mode | stat.S_IXUSR)
        monkeypatch.setattr(avrdude, "AVRDUDE", script)

    return install


def _snapshot(lines: list[str], expected_fuses: bytes = ENROLLED_FUSES) -> avrdude.Snapshot:
    return avrdude.read_snapshot(
        lambda source, stream, line: lines.append(f"{source}:{stream}:{line}"),
        "receiver",
        expected_fuses=expected_fuses,
    )


def test_snapshot_streams_every_memory(fake_avrdude: FakeFactory, tmp_path: Path) -> None:
    """All six memories are split from stdout by their known sizes."""
    fake_avrdude()
    lines: list[str] = []
    snapshot = _snapshot(lines)
    assert snapshot.signature == bytes.fromhex("1e970a")
    assert snapshot.sernum == RECEIVER_SERIAL
    assert len(snapshot.flash) == avrdude.FLASH_SIZE
    assert snapshot.fuses == ENROLLED_FUSES
    assert [path.name for path in tmp_path.iterdir()] == ["avrdude"]
    assert not any(":stdout:" in line for line in lines)


def test_snapshot_rejects_wrong_serial(fake_avrdude: FakeFactory) -> None:
    """A different MCU on the enrolled port is refused."""
    fake_avrdude(serial="00" * 16)
    with pytest.raises(ValueError, match="identity/length/unlocked-state mismatch"):
        _snapshot([])


def test_snapshot_rejects_locked_device(fake_avrdude: FakeFactory) -> None:
    """A locked device is not an unlocked lab target."""
    fake_avrdude(lock="00000000")
    with pytest.raises(ValueError, match="identity/length/unlocked-state mismatch"):
        _snapshot([])


def test_snapshot_rejects_unreviewed_fuses(fake_avrdude: FakeFactory) -> None:
    """Fuses must equal what the caller reviewed, never a stale default."""
    fake_avrdude()
    with pytest.raises(ValueError, match="fuses differ from the reviewed target"):
        _snapshot([], expected_fuses=bytes(16))


def test_snapshot_rejects_short_output(fake_avrdude: FakeFactory) -> None:
    """Truncated stdout cannot be sliced into a snapshot."""
    fake_avrdude(limit=100)
    with pytest.raises(ValueError, match="snapshot failed"):
        _snapshot([])


def test_snapshot_retries_once_at_lower_baud(fake_avrdude: FakeFactory) -> None:
    """A failed fast read is retried at the fallback baud rate."""
    fake_avrdude(fail_fast_baud=True)
    lines: list[str] = []
    _snapshot(lines)
    assert "snapshot-receiver:stderr:baud=115200" in lines
    assert "snapshot-receiver:stderr:baud=57600" in lines


def test_sernum_mismatch_warning_counts_as_failure() -> None:
    """A sernum mismatch exits 0 in avrdude, so the marker must be checked."""
    warning = b"Warning: sernum verification mismatch\n"
    assert avrdude.failed(CommandResult("w", 0, b"", warning))
    assert avrdude.failed(CommandResult("w", 1, b"", b""))
    assert not avrdude.failed(CommandResult("w", 0, b"", b"16 bytes of sernum verified\n"))


def test_same_target_args_are_immediate_not_files() -> None:
    """The writing command verifies identity from memory, not from a snapshot file."""
    snapshot = avrdude.Snapshot(b"", RECEIVER_SERIAL, b"", b"", ENROLLED_FUSES, UNLOCKED)
    args = avrdude.same_target_args(snapshot)
    assert args[0] == "-U"
    assert args[1].startswith("sernum:v:0x42,0x03,0x22,0x40")
    assert args[1].endswith(":m")
    assert args[3].startswith("fuses:v:0x00,0x00,0xf0,0xff")


def test_changes_outside_the_approved_range_are_rejected() -> None:
    """Only the approved Flash page range may differ between snapshots."""
    flash = bytes(1024)
    before = avrdude.Snapshot(b"s", b"n", flash, b"e", b"f", b"l")
    inside = dataclasses.replace(before, flash=flash[:512] + b"\x01" + flash[513:])
    outside = dataclasses.replace(before, flash=b"\x01" + flash[1:])
    avrdude.require_preserved(before, inside, 512, 1024)
    with pytest.raises(ValueError, match="Flash outside approved page range changed"):
        avrdude.require_preserved(before, outside, 512, 1024)
    with pytest.raises(ValueError, match="unapproved fuses change"):
        avrdude.require_preserved(before, dataclasses.replace(before, fuses=b"x"), 512, 1024)


def test_identity_reads_an_unenrolled_board_without_flash(fake_avrdude: FakeFactory) -> None:
    """A replacement board is identified from signature, serial, fuses and lock only."""
    fake_avrdude(serial="aa" * 16, fuses="11" * 16)
    identity = avrdude.read_identity(lambda _s, _t, _l: None, "receiver")
    assert identity.sernum == bytes.fromhex("aa" * 16)
    assert identity.fuses == bytes.fromhex("11" * 16)
    assert identity.signature == bytes.fromhex("1e970a")
    assert identity.lock == UNLOCKED


def test_identity_fails_on_a_truncated_read(fake_avrdude: FakeFactory) -> None:
    """A short read is never an identity."""
    fake_avrdude(limit=2)
    with pytest.raises(ValueError, match="identity read failed"):
        avrdude.read_identity(lambda _s, _t, _l: None, "receiver")
