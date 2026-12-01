"""Doctor checks identity, layout and firmware from readbacks and blocks on any mismatch."""

from collections.abc import Callable
from pathlib import Path

import pytest

from tools import fota_doctor, fota_hil
from tools.adapters.avrdude import Identity, Snapshot
from tools.contract.loader import load_contract
from tools.device_detection.evidence import DeviceRole
from tools.device_detection.hardware_registry import EnrolledDevice
from tools.fota_hil import active_version

ROOT = Path(__file__).resolve().parents[2]
CONTRACT = load_contract(ROOT)
FLASH = 131072
GOOD_FUSES = bytearray(16)
GOOD_FUSES[CONTRACT.fuses.bootsize_offset] = CONTRACT.receiver.bootsize_fuse
GOOD_FUSES[CONTRACT.fuses.codesize_offset] = CONTRACT.receiver.codesize_fuse
UNLOCKED = bytes.fromhex("5cc5c55c")
SERIALS = {DeviceRole.GATEWAY: bytes([1]) * 16, DeviceRole.TRACKER: bytes([2]) * 16}
PORTS = {DeviceRole.GATEWAY: "/dev/ttyUSB7", DeviceRole.TRACKER: "/dev/ttyUSB2"}


def registry(receiver_fuses: bytes = bytes(GOOD_FUSES)) -> dict[DeviceRole, EnrolledDevice]:
    """A two-board enrollment."""
    return {
        DeviceRole.GATEWAY: EnrolledDevice(SERIALS[DeviceRole.GATEWAY], bytes(16)),
        DeviceRole.TRACKER: EnrolledDevice(SERIALS[DeviceRole.TRACKER], receiver_fuses),
    }


def snapshot(role: DeviceRole, fuses: bytes, flash: bytes | None = None) -> Snapshot:
    """A snapshot as the programmer would read it."""
    return Snapshot(
        bytes.fromhex("1e970a"),
        SERIALS[role],
        flash if flash is not None else b"\xff" * FLASH,
        b"\xff" * 512,
        fuses,
        bytes.fromhex("5cc5c55c"),
    )


def reader(fuses: dict[DeviceRole, bytes]) -> Callable[..., Snapshot]:
    """A fake snapshot reader keyed by the programmer role."""
    roles = {"gateway": DeviceRole.GATEWAY, "receiver": DeviceRole.TRACKER}

    def read(_emit: object, role: str, *, expected_fuses: bytes, label: str) -> Snapshot:
        assert expected_fuses == fuses[roles[role]]
        assert label
        return snapshot(roles[role], fuses[roles[role]])

    return read


def bench(entries: dict[DeviceRole, EnrolledDevice]) -> fota_doctor.Bench:
    """A bench with no approved receiver images."""
    return fota_doctor.Bench(entries, CONTRACT, {})


def statuses(checks: list[fota_doctor.Check]) -> dict[str, str]:
    """Map check name to status."""
    return {check.name: check.status for check in checks}


def test_receiver_layout_matching_the_contract_passes() -> None:
    """BOOTSIZE 0x30 and CODESIZE 0x00 satisfy the contract."""
    check = fota_doctor.layout_check(bytes(GOOD_FUSES), CONTRACT)
    assert (check.status, check.name) == ("PASS", "FUSE")
    assert "BOOTSIZE=0x30 CODESIZE=0x00" in check.detail


def test_receiver_bootsize_mismatch_is_blocked_with_both_values() -> None:
    """A readback of BOOTSIZE 0x00 blocks and names expected and actual."""
    bad = bytearray(GOOD_FUSES)
    bad[CONTRACT.fuses.bootsize_offset] = 0
    check = fota_doctor.layout_check(bytes(bad), CONTRACT)
    assert check.status == "BLOCKED"
    assert "expected BOOTSIZE=0x30" in check.detail
    assert "actual BOOTSIZE=0x00" in check.detail


def test_probe_plan_is_read_only_and_names_both_serials() -> None:
    """The approval covers reads only and the exact enrolled serials."""
    plan = fota_doctor.probe_plan(registry())
    assert plan["writes"] == []
    assert plan["serials"] == {"GATEWAY": "01" * 16, "TRACKER": "02" * 16}
    assert plan["operations"]


def test_probe_without_the_matching_approval_is_refused_before_any_read() -> None:
    """No snapshot is read without the exact digest."""
    calls: list[str] = []

    def spy(*_: object, **__: object) -> Snapshot:
        calls.append("read")
        raise AssertionError

    with pytest.raises(PermissionError):
        fota_doctor.probe(print, bench(registry()), "wrong", spy)
    assert calls == []


def test_probe_reports_identity_flash_lock_and_fuses_for_both_boards() -> None:
    """Every live fact is checked and printed per board."""
    entries = registry()
    approval = fota_hil.digest(fota_doctor.probe_plan(entries))
    fuses = {DeviceRole.GATEWAY: bytes(16), DeviceRole.TRACKER: bytes(GOOD_FUSES)}
    checks = fota_doctor.probe(print, bench(entries), approval, reader(fuses))
    result = statuses(checks)
    assert result["SENDER"] == "PASS"
    assert result["RECEIVER"] == "PASS"
    assert result["FLASH"] == "PASS"
    assert result["FUSE"] == "PASS"


def test_probe_blocks_when_the_receiver_boot_layout_disagrees_with_the_contract() -> None:
    """A mismatched Receiver is BLOCKED and nothing else is trusted."""
    bad = bytearray(GOOD_FUSES)
    bad[CONTRACT.fuses.bootsize_offset] = 0
    entries = registry(bytes(bad))
    approval = fota_hil.digest(fota_doctor.probe_plan(entries))
    fuses = {DeviceRole.GATEWAY: bytes(16), DeviceRole.TRACKER: bytes(bad)}
    checks = fota_doctor.probe(print, bench(entries), approval, reader(fuses))
    assert statuses(checks)["FUSE"] == "BLOCKED"


def test_active_version_is_the_manifest_application_matching_the_readback(tmp_path: Path) -> None:
    """The version comes from flash contents, never from history."""
    images = {1: b"\x11" * 512, 2: b"\x22" * 512}
    flash = b"\xff" * 1024 + images[2]
    assert active_version(flash, images, 1024) == 2
    assert active_version(b"\xff" * len(flash), images, 1024) is None


def test_passive_blocks_when_an_adapter_is_not_accessible() -> None:
    """Unreadable adapters block before any active step."""
    checks = fota_doctor.adapter_checks(registry(), PORTS, lambda _path: False, lambda _path: True)
    assert [check.status for check in checks] == ["BLOCKED", "BLOCKED"]


def test_passive_blocks_a_board_that_was_not_found_by_serial() -> None:
    """A single attached board passes while the absent one is blocked."""
    only_receiver = {DeviceRole.TRACKER: PORTS[DeviceRole.TRACKER]}
    checks = fota_doctor.adapter_checks(
        registry(), only_receiver, lambda _path: True, lambda _path: True
    )
    assert [check.status for check in checks] == ["BLOCKED", "PASS"]


def test_missing_board_detail_names_its_serial_and_each_unusable_port() -> None:
    """The BLOCKED line says which board is missing and why each adapter could not answer."""
    only_receiver = {DeviceRole.TRACKER: PORTS[DeviceRole.TRACKER]}
    why = {"/dev/ttyUSB0": "no UPDI echo: re-seat the wire"}
    checks = fota_doctor.adapter_checks(
        registry(), only_receiver, lambda _path: True, lambda _path: True, why
    )
    assert SERIALS[DeviceRole.GATEWAY].hex() in checks[0].detail
    assert "/dev/ttyUSB0: no UPDI echo: re-seat the wire" in checks[0].detail


def test_passive_passes_with_accessible_distinct_adapters() -> None:
    """Accessible locators pass."""
    checks = fota_doctor.adapter_checks(registry(), PORTS, lambda _path: True, lambda _path: True)
    assert [check.status for check in checks] == ["PASS", "PASS"]


def test_missing_tool_blocks_and_exit_code_follows_the_worst_status() -> None:
    """Exit 2 for blocked, 1 for failed, 0 otherwise."""
    checks = fota_doctor.tool_checks(lambda name: None if name == "fuser" else "/bin/" + name)
    assert [check.status for check in checks if check.detail.startswith("fuser")] == ["BLOCKED"]
    ok, blocked, failed = (
        fota_doctor.Check(status, "X", "") for status in ("PASS", "BLOCKED", "FAIL")
    )
    assert fota_doctor.exit_code([ok]) == 0
    assert fota_doctor.exit_code([ok, blocked]) == 2
    assert fota_doctor.exit_code([blocked, failed]) == 1


def test_identity_plan_binds_the_role_and_its_adapter() -> None:
    """Approving one board's identity read never covers the other."""
    boards = registry()
    receiver = fota_doctor.identity_plan(boards, DeviceRole.TRACKER)
    gateway = fota_doctor.identity_plan(boards, DeviceRole.GATEWAY)
    assert receiver["writes"] == []
    assert fota_hil.digest(receiver) != fota_hil.digest(gateway)


def test_identity_checks_report_a_replacement_board_as_different() -> None:
    """The live serial is printed and compared with, never trusted from, the enrollment."""
    enrolled = registry()[DeviceRole.TRACKER]
    other = Identity(bytes.fromhex("1e970a"), bytes([0xAA]) * 16, enrolled.fuses, UNLOCKED)
    checks = fota_doctor.identity_checks(other, enrolled)
    assert checks[0].status == "PASS"
    assert "aa" * 16 in checks[0].detail
    assert any(item.status == "BLOCKED" and "differs" in item.detail for item in checks)
    same = Identity(bytes.fromhex("1e970a"), enrolled.serial_number, enrolled.fuses, UNLOCKED)
    assert all(item.status == "PASS" for item in fota_doctor.identity_checks(same, enrolled))
