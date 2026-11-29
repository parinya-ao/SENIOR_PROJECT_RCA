"""The lab image is written only under the exact approval of its bytes and target."""

from pathlib import Path
from sys import executable
from textwrap import dedent

import pytest

from tests.fixtures import hexbuilder
from tools import fota_backup, fota_lab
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


def test_plan_binds_the_image_digest_and_a_page_rounded_range(tmp_path: Path) -> None:
    """A different image or length is a different approval."""
    root = _root(tmp_path)
    first = fota_lab.lab_plan(_hex(tmp_path, IMAGE), root)
    assert first["write"] == [0, 1024]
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
    assert plan["erase"] == {"scope": "pages", "first_page": 0, "last_page": 1, "chip_erase": False}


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


def test_media_approval_is_bound_to_the_live_fat_extent() -> None:
    """The test file is authorized only within the observed FAT volume."""
    line = "[RECEIVER] SD_VOLUME start=2048 sectors=100000 capacity=120000"
    plan = fota_lab.media_plan([line], "image-digest")
    assert plan["fat_lba"] == [2048, 102048]
    assert plan["path"] == "0:/SDTEST.BIN"
    assert (
        plan["create_new_bytes"] + sum(plan["append_trials"]) + sum(plan["append_matrix"]) == 12544
    )
    changed = fota_lab.media_plan([line.replace("100000", "99999")], "image-digest")
    assert digest(plan) != digest(changed)
    with pytest.raises(ValueError, match="bounds"):
        fota_lab.media_plan([line.replace("120000", "100000")], "image-digest")


@pytest.mark.parametrize("corrupt", [False, True])
@pytest.mark.parametrize("power_cycle", [False, True])
def test_standalone_compares_the_actual_bytes_returned_by_the_monitor(
    corrupt: bool, power_cycle: bool
) -> None:
    """A basic check uses one command, and both modes catch corruption after reopening."""
    case = 8 if power_cycle else 7
    length = 513 if power_cycle else 512
    suffix = f"{case:02}001"
    command = ("W" if power_cycle else "C") + suffix
    script = dedent(f"""\
        import sys
        def emit(line):
            print('[RECEIVER] ' + line, flush=True)

        command = {command!r}
        assert sys.stdin.read(6) == command
        emit('SD_IN 0 512')
        data = bytearray.fromhex(sys.stdin.read(1024))
        assert data[:4] == bytes([0, 29, 58, 87])
        if {power_cycle!r}:
            emit('SD_IN 512 1')
            data += bytes.fromhex(sys.stdin.read(2))
            assert data[-1] == 2
            emit('SD_OFF disk=01')
            emit(f'SDLAB_DONE {{command}} result=0 length={length} drops=0')
            command = 'V{suffix}'
            assert sys.stdin.read(6) == command
        if {corrupt!r}:
            data[-1] ^= 1
        for offset in range(0, len(data), 48):
            emit(f'SD_OUT {{offset}} {{data[offset:offset + 48].hex()}}')
            assert sys.stdin.read(1) == '+'
        emit('SD_OFF disk=01')
        emit(f'SDLAB_DONE {{command}} result=0 length={length} drops=0')
        sys.stdin.read()
    """)
    capture = Capture(
        {"receiver": "fake"}, lambda _: None, launcher=lambda *_: [executable, "-u", "-c", script]
    )
    capture.connect("receiver")
    try:
        result = fota_lab.stream_case(capture, case, 1, power_cycle=power_cycle)
    finally:
        capture.close("receiver")
    assert result["bytes"] == length
    assert result["mismatches"] == int(corrupt)
    assert result["first_mismatch"] == (length - 1 if corrupt else None)
    assert (result["expected_sha256"] == result["actual_sha256"]) is not corrupt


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


def test_stream_approval_binds_the_observed_volume_and_new_file_names() -> None:
    """The authorization names the exact five files and changes with the volume ID."""
    volume = "[RECEIVER] SD_VOLUME start=2048 sectors=100000 capacity=120000"
    media = "[RECEIVER] SD_MEDIA id=12ABCDEF"
    plan = fota_lab.stream_plan([volume, media], "image", 3)
    assert plan["create_new"] == {
        "S07003.BIN": 512,
        "S08003.BIN": 513,
        "S11003.BIN": 4096,
        "S13003.BIN": 12544,
        "S14003.BIN": 65536,
    }
    assert digest(plan) != digest(fota_lab.stream_plan([volume, media], "image", 4))
    assert digest(plan) != digest(fota_lab.stream_plan([volume, media[:-1] + "0"], "image", 3))
    with pytest.raises(ValueError, match="volume ID"):
        fota_lab.stream_plan([volume], "image", 3)
