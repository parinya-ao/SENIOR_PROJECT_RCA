"""The Gateway adapter builds a Sender around the image and restores generated files."""

from pathlib import Path
from typing import Any

from tools.contract.loader import load_contract
from tools.core.errors import FirmwareError
from tools.firmware import deploy
from tools.firmware.deploy import DeploymentTarget, DeployProgress, DeployStage
from tools.firmware.domain import FirmwareFormat, FirmwareMetadata
from tools.firmware.service import validate
from tools.fota_gateway import EmbeddedImageGateway

ROOT = Path(__file__).resolve().parents[2]
CONTRACT = load_contract(ROOT)
PAYLOAD = bytes(range(1, 251)) * 3
TARGET = DeploymentTarget(1, "aa" * 10, "bb" * 10)
ORIGINAL = {"firmware_image.bin": b"original-bin", "firmware_image.h": b"original-header"}


def _firmware() -> Any:
    metadata = FirmwareMetadata(2, FirmwareFormat.BIN, "AVR128DA28", 0x6000)
    return validate(PAYLOAD, metadata, CONTRACT)


def _generated(tmp_path: Path) -> Path:
    folder = tmp_path / "generated"
    folder.mkdir()
    for name, data in ORIGINAL.items():
        (folder / name).write_bytes(data)
    return folder


class _Spy:
    def __init__(self, generated: Path, fail: str | None = None) -> None:
        self.generated = generated
        self.fail = fail
        self.built: list[tuple[int, bytes, bytes]] = []
        self.programmed: list[tuple[int, Path]] = []

    def build(self, session: Any, version: int, binary: bytes) -> dict[str, Any]:
        (self.generated / "firmware_image.bin").write_bytes(binary)
        self.built.append((version, binary, (self.generated / "firmware_image.bin").read_bytes()))
        if self.fail:
            raise FirmwareError(self.fail)
        return {"build_id": "c" * 64}

    def program(self, emit: Any, row: dict[str, Any], version: int, folder: Path) -> None:
        self.programmed.append((version, folder))


def _run(tmp_path: Path, spy: _Spy) -> tuple[Any, list[DeployProgress]]:
    gateway = EmbeddedImageGateway(print, spy.generated, build=spy.build, program=spy.program)
    firmware = _firmware()
    plan = deploy.prepare(firmware, TARGET, CONTRACT)
    seen: list[DeployProgress] = []
    result = deploy.deploy(plan, firmware, gateway, deploy.plan_digest(plan), seen.append)
    return result, seen


def test_install_builds_with_the_page_padded_image_and_programs(tmp_path: Path) -> None:
    """The Sender embeds the page-padded payload and the same row is programmed."""
    spy = _Spy(_generated(tmp_path))
    result, seen = _run(tmp_path, spy)
    assert result.status == "PASS"
    assert result.sender_build_id == "c" * 64
    assert spy.built[0][0:2] == (2, _firmware().image.programming_bytes)
    assert spy.programmed[0][0] == 2
    assert [item.stage for item in seen] == [
        DeployStage.VALIDATED,
        DeployStage.BUILDING,
        DeployStage.LINKED_PAYLOAD_VERIFIED,
        DeployStage.PROGRAMMING,
        DeployStage.READBACK_VERIFIED,
    ]


def test_generated_files_restored_after_build(tmp_path: Path) -> None:
    """The tracked generated image is exactly as it was after a successful deploy."""
    generated = _generated(tmp_path)
    _run(tmp_path, _Spy(generated))
    assert {name: (generated / name).read_bytes() for name in ORIGINAL} == ORIGINAL


def test_generated_files_restored_when_build_fails(tmp_path: Path) -> None:
    """A failed build still leaves generated files unchanged and programs nothing."""
    generated = _generated(tmp_path)
    spy = _Spy(generated, fail="Sender linked payload differs from the approved Receiver BIN")
    result, _ = _run(tmp_path, spy)
    assert result.status == "FAIL"
    assert result.reason is not None
    assert "linked payload" in result.reason
    assert spy.programmed == []
    assert {name: (generated / name).read_bytes() for name in ORIGINAL} == ORIGINAL


def test_missing_generated_file_is_a_failure_not_a_partial_write(tmp_path: Path) -> None:
    """Without originals to restore, nothing is built."""
    generated = tmp_path / "generated"
    generated.mkdir()
    spy = _Spy(generated)
    result, _ = _run(tmp_path, spy)
    assert result.status == "FAIL"
    assert spy.built == []
