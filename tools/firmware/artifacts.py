"""Build and independently verify the FOTA artifact set: Golden, versions 1..N, Sender images."""

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import zlib
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from tools.contract.loader import load_contract
from tools.contract.schema import Contract
from tools.core.errors import FirmwareError
from tools.firmware.adapters.avr_elf import image_bytes
from tools.firmware.adapters.intel_hex import parse_intel_hex
from tools.firmware.linked import IMAGE_SECTION, Target, inspect_elf
from tools.generation import application, image, service

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config/config.toml"
ARTIFACTS = Path(os.environ.get("FOTA_ARTIFACTS_DIR", ROOT / "artifacts/fota"))
MIN_CAMPAIGN = 2
MANIFEST_SCHEMA = 2
GOLDEN_FILE = "golden.bin"


def _file_info(path: Path) -> dict[str, str | int]:
    data = path.read_bytes()
    return {
        "file": path.name,
        "bytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        "crc32": f"{zlib.crc32(data):08x}",
    }


def _build(environment: str, build_dir: Path, **variables: str) -> Path:
    """Run one PlatformIO build in an isolated build directory; return its output folder."""
    environ = {k: v for k, v in os.environ.items() if not k.startswith("FOTA_")}
    environ.update(variables, PLATFORMIO_BUILD_DIR=str(build_dir))
    subprocess.run(["pio", "run", "-e", environment], cwd=ROOT, env=environ, check=True)  # noqa: S603, S607
    return build_dir / environment


@dataclass(frozen=True)
class Session:
    """Inputs shared by every build of one artifact set."""

    folder: Path
    work: Path
    objdump: str
    contract: Contract


def _publish(
    session: Session, target: Target, name: str, source: Path
) -> tuple[dict[str, Any], bytes]:
    """Copy one build, verify ELF/HEX/regions, and describe it; also return its flat binary."""
    folder, objdump, contract = session.folder, session.objdump, session.contract
    elf = Path(shutil.copyfile(source / "firmware.elf", folder / f"{name}.elf"))
    hex_ = Path(shutil.copyfile(source / "firmware.hex", folder / f"{name}.hex"))
    linked = inspect_elf(elf, objdump, target, contract)
    if linked.memory != parse_intel_hex(hex_.read_text()):
        msg = f"{name} ELF/HEX load bytes differ"
        raise FirmwareError(msg)
    binary, padded = image_bytes(linked.memory, linked.start, contract.geometry.page_bytes)
    files = {extension: _file_info(path) for extension, path in (("elf", elf), ("hex", hex_))}
    if target is Target.RECEIVER:
        path = folder / f"{name}.bin"
        path.write_bytes(binary)
        files["bin"] = _file_info(path)
    size_tool = str(Path(objdump).with_name("avr-size"))
    sizes = subprocess.check_output([size_tool, "-B", str(elf)], text=True).splitlines()[1].split()  # noqa: S603
    identity = (source / "build_identity.txt").read_text().splitlines()
    return {
        "build_id": identity[0],
        "environment": target.value,
        "flash_region": [linked.start, linked.end],
        "write_range": [linked.start, linked.start + len(padded)],
        "flash_bytes": len(linked.memory),
        "image_bytes": len(binary),
        "static_sram_bytes": int(sizes[1]) + int(sizes[2]),
        "loads": [asdict(load) | {"end": load.end} for load in linked.loads],
        "files": files,
    }, binary


def _receiver(session: Session, version: int) -> tuple[dict[str, Any], bytes]:
    contract = session.contract
    behavior = application.GOLDEN if version == 0 else application.behavior_for(version)
    source = _build(
        "receiver",
        session.work / f"receiver-v{version}",
        FOTA_VERSION=str(version),
        FOTA_BEHAVIOR=behavior,
    )
    name = "golden" if version == 0 else f"receiver-v{version}"
    row, binary = _publish(session, Target.RECEIVER, name, source)
    interval = application.led_interval_ms(
        contract.led_slow_ms, contract.led_fast_ms, version, behavior
    )
    return row | {"version": version, "behavior": behavior, "led_interval_ms": interval}, binary


def build_sender(session: Session, version: int, binary: bytes) -> dict[str, Any]:
    """Link the Sender around ``binary`` and verify its embedded payload equals it."""
    contract, folder = session.contract, session.folder
    gateway = contract.gateway
    source_window = gateway.image_source
    if source_window is None:
        msg = "contract has no Sender embedded-image window"
        raise FirmwareError(msg)
    image.check_fits(
        len(binary),
        contract.receiver.app_region.end - contract.receiver.app_region.start,
        source_window.start,
        source_window.end,
    )
    image.write(ROOT / "generated", binary, version)
    source = _build("sender", session.work / f"sender-v{version}")
    row, _ = _publish(session, Target.SENDER, f"sender-v{version}", source)
    (load,) = (item for item in row["loads"] if item["name"] == IMAGE_SECTION)
    elf = (folder / f"sender-v{version}.elf").read_bytes()
    if load["start"] != source_window.start or elf[load["offset"] :][: load["size"]] != binary:
        msg = "Sender linked payload differs from the approved Receiver BIN"
        raise FirmwareError(msg)
    return row | {"version": version}


def _golden(folder: Path, row: dict[str, Any]) -> None:
    """Golden is write-once: an existing artifact with a different hash is never replaced."""
    existing = ARTIFACTS / GOLDEN_FILE
    if (
        existing.exists()
        and hashlib.sha256(existing.read_bytes()).hexdigest() != (row["files"]["bin"]["sha256"])
    ):
        shutil.rmtree(folder, ignore_errors=True)
        msg = "Golden artifact already published with a different hash; refusing to replace it"
        raise FirmwareError(msg)


def toolchain_objdump() -> str:
    """Return the PlatformIO AVR objdump path."""
    core = Path(os.environ.get("PLATFORMIO_CORE_DIR", str(Path.home() / ".platformio")))
    return str(core / "packages/toolchain-atmelavr/bin/avr-objdump")


def build_set(campaign: int) -> None:
    """Publish a verified manifest after the whole artifact set for ``campaign`` updates exists."""
    if campaign < MIN_CAMPAIGN:
        msg = f"campaign must install at least version {MIN_CAMPAIGN}"
        raise FirmwareError(msg)
    problems = service.drift(ROOT)
    if problems:
        msg = "generated files out of date: " + "; ".join(problems)
        raise FirmwareError(msg)
    contract = load_contract(ROOT)
    objdump = toolchain_objdump()
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    with (
        tempfile.TemporaryDirectory(dir=ARTIFACTS) as temporary,
        tempfile.TemporaryDirectory() as work_name,
    ):
        folder = Path(temporary)
        session = Session(folder, Path(work_name), objdump, contract)
        applications: dict[str, dict[str, Any]] = {}
        binaries: dict[int, bytes] = {}
        for version in range(campaign + 1):
            row, binaries[version] = _receiver(session, version)
            applications[str(version)] = row
            if version == 0:
                _golden(folder, row)
        digests = {row["files"]["bin"]["sha256"] for row in applications.values()}
        if len(digests) != len(applications):
            msg = "every Receiver version must produce a distinct image"
            raise FirmwareError(msg)
        senders = {
            str(version): build_sender(session, version, binaries[version])
            for version in range(MIN_CAMPAIGN, campaign + 1)
        }
        boot_row, _ = _publish(
            session,
            Target.RECEIVER_BOOT,
            "receiver_boot",
            _build("receiver_boot", session.work / "boot"),
        )
        manifest = {
            "schema_version": MANIFEST_SCHEMA,
            "upstream_commit": contract.upstream_commit,
            "applications": applications,
            "senders": senders,
            "boot": boot_row,
        }
        for artifact in folder.iterdir():
            artifact.replace(ARTIFACTS / artifact.name)
        staged = folder / "manifest.json"
        staged.write_text(json.dumps(manifest, indent=2) + "\n")
        staged.replace(ARTIFACTS / "manifest.json")
