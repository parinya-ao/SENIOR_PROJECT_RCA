"""The lab image is written only under the exact approval of its bytes and target."""

import re
from pathlib import Path
from sys import executable
from types import SimpleNamespace
from textwrap import dedent

import pytest

from tests.fixtures import hexbuilder
from tools import fota_backup, fota_hil, fota_lab
from tools.adapters import avrdude, commands
from tools.adapters.capture import Capture
from tools.fota_hil import digest

ORIGINAL_SERIAL = "42032240221092150158013400000000"
IMAGE = {address: 0x5A for address in range(0, 600)}


def _hex(tmp_path: Path, memory: dict[int, int]) -> Path:
    path = tmp_path / "lab.hex"
    path.write_text(hexbuilder.image(memory))
    return path


def _root(tmp_path: Path, flash: bytes = b"\xff") -> Path:
    folder = tmp_path / "backups" / ORIGINAL_SERIAL
    folder.mkdir(parents=True)
    for name in fota_backup.MEMORIES:
        (folder / f"{name}.bin").write_bytes(flash if name == "flash" else b"\x00")
    return tmp_path / "backups"


def test_plan_binds_the_image_digest_and_the_fixed_authorized_pages(tmp_path: Path) -> None:
    """A different image is a different approval; the range is always pages 0-59."""
    root = _root(tmp_path)
    first = fota_lab.lab_plan(_hex(tmp_path, IMAGE), root)
    assert first["write"] == [0, 30720]
    other = fota_lab.lab_plan(_hex(tmp_path, {**IMAGE, 7: 0x00}), root)
    assert digest(dict(first)) != digest(dict(other))


def test_flash_refuses_a_wrong_approval_before_touching_hardware(tmp_path: Path) -> None:
    """No programmer command is issued without the exact digest."""
    seen: list[tuple[str, str, str]] = []
    with pytest.raises(PermissionError):
        fota_lab.flash_lab(
            lambda *item: seen.append(item), "0" * 64, _hex(tmp_path, IMAGE), _root(tmp_path)
        )
    assert seen == []


def test_plan_states_the_erase_boundaries_and_forbids_chip_erase(tmp_path: Path) -> None:
    """The approval shows exactly which pages are erased."""
    plan = fota_lab.lab_plan(_hex(tmp_path, IMAGE), _root(tmp_path))
    erase = {"scope": "pages", "first_page": 0, "last_page": 59, "chip_erase": False}
    assert plan["erase"] == erase


def test_plan_changes_when_the_board_state_changes(tmp_path: Path) -> None:
    """A different backed-up state is a different approval."""
    image = _hex(tmp_path, IMAGE)
    first = fota_lab.lab_plan(image, _root(tmp_path / "a"))
    other = fota_lab.lab_plan(image, _root(tmp_path / "b", flash=b"\x01"))
    assert digest(dict(first)) != digest(dict(other))


def test_plan_is_blocked_without_a_backup(tmp_path: Path) -> None:
    """No stored backup, no plan."""
    with pytest.raises(FileNotFoundError):
        fota_lab.lab_plan(_hex(tmp_path, IMAGE), tmp_path / "none")


def test_plan_carries_the_hash_of_flash_outside_the_write_range(tmp_path: Path) -> None:
    """The executor's baseline check needs the backed-up Flash outside the pages to be written."""
    plan = fota_lab.lab_plan(_hex(tmp_path, IMAGE), _root(tmp_path))
    assert len(plan["baseline"]["flash_outside"]) == 64


def test_plan_targets_original_receiver_and_protects_userrow(tmp_path: Path) -> None:
    """Temporary image authorizations identify the original board and both protected snapshots."""
    plan = fota_lab.lab_plan(_hex(tmp_path, IMAGE), _root(tmp_path))
    assert plan["serial"] == ORIGINAL_SERIAL
    assert plan["bootsize"] == "0x00"
    assert "usersig" in plan["baseline"]


@pytest.mark.parametrize(
    "reply",
    [
        b"SDLAB_DONE f result=0 length=0 drops=1\n",
        b"SDLAB_DONE f result=9 length=0 drops=0\n",
        b"SDLAB_DONE f result=0 length=0 drops=0",
    ],
)
def test_sd_command_rejects_incomplete_or_failed_evidence(reply: bytes) -> None:
    """A stale, incomplete or failed reply cannot authorize a downstream write."""
    from sys import executable  # noqa: PLC0415

    from tools.adapters.capture import Capture  # noqa: PLC0415

    script = f"import sys; sys.stdin.read(1); sys.stdout.buffer.write(b'[RECEIVER] ' + {reply!r})"
    capture = Capture(
        {"receiver": "fake"}, lambda _: None, launcher=lambda *_: [executable, "-c", script]
    )
    capture.connect("receiver")
    try:
        with pytest.raises(OSError):
            fota_lab.sd_command(capture, "f")
    finally:
        capture.close("receiver")


def test_sd_command_stops_on_unexpected_reset() -> None:
    """An apparently successful reply after a reset cannot advance the campaign."""
    script = (
        "import sys; sys.stdin.read(1); print('[RECEIVER] SDLAB_RESET flags=01'); "
        "print('[RECEIVER] SDLAB_DONE f result=0 length=0 drops=0', flush=True); sys.stdin.read()"
    )
    capture = Capture(
        {"receiver": "fake"}, lambda _: None, launcher=lambda *_: [executable, "-u", "-c", script]
    )
    capture.connect("receiver")
    try:
        with pytest.raises(OSError, match="unexpected reset"):
            fota_lab.sd_command(capture, "f")
    finally:
        capture.close("receiver")


def test_image_larger_than_the_authorized_pages_is_refused(tmp_path: Path) -> None:
    """An image reaching page 60 is outside the authorized scope."""
    with pytest.raises(ValueError, match="pages 0-59"):
        fota_lab.lab_plan(_hex(tmp_path, {0: 1, 30720: 1}), _root(tmp_path))


def test_ascii_payload_is_full_readable_key_value_text() -> None:
    """Every size is filled exactly with printable ASCII lines after the header."""
    for size in (512, 102400):
        data = fota_lab.ascii_payload("HELLO world 1", size)
        assert len(data) == size
        lines = data.decode("ascii").split("\n")
        assert lines[0] == "HELLO world 1"
        assert lines[-1] == ""
        assert all(re.fullmatch(r"key\d{5}=[0-9a-f]+", line) for line in lines[1:-1])


def test_ascii_payloads_differ_between_calls() -> None:
    """Random values make a.bin differ from b.bin even with the same header."""
    assert fota_lab.ascii_payload("HELLO world 1", 512) != fota_lab.ascii_payload(
        "HELLO world 1", 512
    )


def test_ascii_payload_rejects_a_size_smaller_than_one_line() -> None:
    """A size that cannot end on a whole line is refused."""
    with pytest.raises(ValueError, match="too small"):
        fota_lab.ascii_payload("HELLO world 1", 20)


MONITOR = dedent("""\
    import sys
    def emit(line):
        print('[RECEIVER] ' + line, flush=True)

    def serve(command, length, corrupt_at=None):
        assert sys.stdin.read(2) == command
        data = bytearray()
        for offset in range(0, length, 512):
            size = min(512, length - offset)
            emit(f'SD_IN {offset} {size}')
            data += bytes.fromhex(sys.stdin.read(2 * size))
        if corrupt_at is not None:
            data[corrupt_at] ^= 1
        for offset in range(0, length, 48):
            emit(f'SD_OUT {offset} {data[offset:offset + 48].hex()}')
            assert sys.stdin.read(1) == '+'
        emit('SD_OFF disk=01')
        emit(f'SDLAB_DONE {command} result=0 length={length} drops=0')
""")


def _monitor(script: str) -> Capture:
    capture = Capture(
        {"receiver": "fake"}, lambda _: None, launcher=lambda *_: [executable, "-u", "-c", script]
    )
    capture.connect("receiver")
    return capture


def test_check_writes_and_verifies_the_three_files() -> None:
    """a.bin, b.bin and the 100 KiB file are compared byte for byte by the host."""
    script = MONITOR + "serve('CA', 512)\nserve('CB', 512)\nserve('CR', 102400)\nsys.stdin.read()\n"
    capture = _monitor(script)
    try:
        report = fota_lab.check_files(capture)
    finally:
        capture.close("receiver")
    assert [item["file"] for item in report["files"]] == ["a.bin", "b.bin", "r100k.bin"]
    assert report["files_verified"] == 3
    assert report["bytes_written"] == report["bytes_read"] == 103424
    assert report["mismatches"] == 0
    first, second = report["files"][:2]
    assert first["text"] != second["text"]
    assert first["text"].startswith("HELLO world 1\n")
    assert second["text"].startswith("HELLO world 2\n")


def test_check_reports_the_first_corrupt_byte_and_stops() -> None:
    """A flipped byte on read-back fails the check at the right offset."""
    capture = _monitor(MONITOR + "serve('CA', 512, corrupt_at=7)\nsys.stdin.read()\n")
    try:
        with pytest.raises(OSError, match=r"a\.bin at 7"):
            fota_lab.check_files(capture)
    finally:
        capture.close("receiver")


def test_provisioned_plan_expects_the_fused_receiver_and_is_its_own_approval(
    tmp_path: Path,
) -> None:
    """Re-provisioning needs the SD probe on a Receiver that already carries BOOTSIZE=0x30."""
    image = _hex(tmp_path, IMAGE)
    standalone = fota_lab.lab_plan(image, _root(tmp_path / "a"))
    provisioned = fota_lab.lab_plan(image, _root(tmp_path / "b"), provisioned=True)
    assert (standalone["bootsize"], provisioned["bootsize"]) == ("0x00", "0x30")
    assert digest(dict(standalone)) != digest(dict(provisioned))


def _identity(fuses: bytes) -> avrdude.Identity:
    return avrdude.Identity(
        avrdude.SIGNATURE, bytes.fromhex(ORIGINAL_SERIAL), fuses, avrdude.UNLOCKED
    )


def _unowned(monkeypatch: pytest.MonkeyPatch, fuses: bytes) -> None:
    done = SimpleNamespace(code=commands.FUSER_UNUSED)
    monkeypatch.setattr(commands, "run_command", lambda *_: done)
    monkeypatch.setattr(avrdude, "read_identity", lambda *_a, **_k: _identity(fuses))


def test_the_standalone_probe_is_refused_on_a_fused_receiver(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Without --provisioned a BOOTSIZE=0x30 board is not the reviewed original."""
    fused = fota_hil.provisioned_fuses(fota_lab.original_receiver().fuses)
    _unowned(monkeypatch, fused)
    target = fota_hil.LabTarget(bytes.fromhex(ORIGINAL_SERIAL), fused, str(tmp_path))
    with pytest.raises(ValueError, match="BOOTSIZE=0x00"):
        fota_lab.identify_original(lambda *_: None, target)
    fota_lab.identify_original(lambda *_: None, target, provisioned=True)


def test_a_provisioned_probe_is_refused_on_an_unfused_receiver(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """--provisioned never accepts a board whose fuses are not the provisioned ones."""
    original = fota_lab.original_receiver().fuses
    _unowned(monkeypatch, original)
    target = fota_hil.LabTarget(
        bytes.fromhex(ORIGINAL_SERIAL), fota_hil.provisioned_fuses(original), str(tmp_path)
    )
    with pytest.raises(ValueError, match="fuses"):
        fota_lab.identify_original(lambda *_: None, target, provisioned=True)
