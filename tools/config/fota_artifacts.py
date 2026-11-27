"""Build and independently verify the AVR FOTA artifact set."""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import zlib
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from tools.config import fota_config
from tools.config.generate_lora_config import load_radio_profile
from tools.device_detection.firmware_identity import parse_ihex_image
from tools.receiver_boot import reset_target

ROOT = fota_config.ROOT
CONFIG = ROOT / "config/config.toml"
ARTIFACTS = ROOT / "artifacts/fota"
AVR_VECTORS = 41
VECTOR_BYTES = 4
SECTION = re.compile(
    r"^\s*\d+\s+(\S+)\s+([0-9a-f]+)\s+([0-9a-f]+)\s+([0-9a-f]+)\s+([0-9a-f]+)[^\n]*\n"
    r"[^\n]*\bLOAD\b",
    re.MULTILINE,
)
CCP_WRITE = (
    r"ldi\s+(r\d+), 0xD8[^\n]*\n"
    r"[^\n]*ldi\s+(r\d+), 0x{value:02X}[^\n]*\n"
    r"[^\n]*out\s+0x34, \1[^\n]*\n"
    r"[^\n]*sts\s+0x0110, \2\b"
)
BOOT_ENV = "receiver_fota_boot"
GATEWAY_ENV = "sender_fota"
UPGRADE_ENV = "receiver_fota_v2"
TEXT_SECTION = ".text"
IMAGE_SECTION = ".fota_image"


@dataclass(frozen=True)
class LoadRange:
    """One ELF section with initialized bytes loaded into Flash."""

    name: str
    start: int
    size: int
    offset: int

    @property
    def end(self) -> int:
        """Return the exclusive load end."""
        return self.start + self.size


def validate_loads(
    loads: list[LoadRange],
    elf: bytes,
    start: int,
    end: int,
    page: int,
) -> dict[int, int]:
    """Check every LMA, file slice and page-rounded write against its region."""
    text = next((section for section in loads if section.name == TEXT_SECTION), None)
    if text is None or text.start != start or start % page:
        msg = f"missing .text at 0x{start:X} or unaligned origin"
        raise ValueError(msg)
    memory: dict[int, int] = {}
    for load in sorted(loads, key=lambda section: section.start):
        page_end = ((load.end + page - 1) // page) * page
        if load.start < start or page_end > end or load.offset + load.size > len(elf):
            msg = f"{load.name} outside approved Flash range or ELF bounds"
            raise ValueError(msg)
        for address in range(load.start, load.end):
            if address in memory:
                msg = f"overlapping ELF load sections at 0x{address:X}"
                raise ValueError(msg)
            memory[address] = elf[load.offset + address - load.start]
    return memory


def image_bytes(memory: dict[int, int], start: int, page: int) -> tuple[bytes, bytes]:
    """Expand sparse bytes and derive the separately padded programming image."""
    end = max(memory) + 1
    binary = bytes(memory.get(address, 0xFF) for address in range(start, end))
    return binary, binary + b"\xff" * (-(end - start) % page)


def _objdump(elf: Path, option: str, command: str) -> str:
    return subprocess.check_output([command, option, str(elf)], text=True)  # noqa: S603


def _vectors(disassembly: str, memory: dict[int, int], origin: int, text_end: int) -> int:
    marker = re.search(r"^([0-9a-f]+) <__vectors>:", disassembly, re.MULTILINE)
    if marker is None or int(marker[1], 16) != origin:
        msg = "ELF interrupt vector origin disagrees with configured Flash origin"
        raise ValueError(msg)
    for index in range(AVR_VECTORS):
        address = origin + index * VECTOR_BYTES
        target = reset_target(
            bytes(memory[address + byte] for byte in range(VECTOR_BYTES)), address
        )
        if not origin + AVR_VECTORS * VECTOR_BYTES <= target < text_end or target % 2:
            msg = f"interrupt vector {index} targets 0x{target:X} outside .text"
            raise ValueError(msg)
    return reset_target(bytes(memory[origin + byte] for byte in range(VECTOR_BYTES)), origin)


def _interrupt_contract(disassembly: str, reset: int, app_start: int, *, boot: bool) -> None:
    startup = re.search(
        rf"^{reset:08x} <[^>]+>:\n(.*?)(?=^[0-9a-f]+ <__do_(?:clear_bss|copy_data)>:)",
        disassembly,
        re.M | re.S,
    )
    if startup is None or not re.search(CCP_WRITE.format(value=0x40 if boot else 0), startup[1]):
        msg = "missing protected IVSEL write in reset startup"
        raise ValueError(msg)
    if boot:
        handoff = (
            rf"cli[^\n]*\n[^\n]*{CCP_WRITE.format(value=0)}"
            rf"(?:[^\n]*\n){{1,10}}[^\n]*jmp\s+0x{app_start:x}\b"
        )
        if re.search(handoff, disassembly) is None:
            msg = f"missing interrupt-disabled IVSEL handoff to 0x{app_start:X}"
            raise ValueError(msg)


def _load_contract(config: dict[str, Any], environment: str) -> tuple[int, int, int]:
    boot = config["fota"]["bootloader"]
    page = int(config["flash"]["page_bytes"])
    if environment == BOOT_ENV:
        return 0, int(boot["app_start"]), page
    if environment in ("receiver_fota", "receiver_fota_v2", "receiver_fota_golden"):
        return int(boot["app_start"]), int(boot["app_end"]), page
    if environment == GATEWAY_ENV:
        return 0, int(config["flash"]["gateway_end"]), page
    msg = f"unknown FOTA target {environment}"
    raise ValueError(msg)


def inspect_elf(
    elf: Path,
    objdump: str,
    environment: str,
    config: dict[str, Any],
) -> tuple[list[LoadRange], dict[int, int]]:
    """Validate Flash loads, vectors and the Tracker interrupt handoff."""
    start, end, page = _load_contract(config, environment)
    loads = [
        LoadRange(name, int(lma, 16), int(size, 16), int(offset, 16))
        for name, size, _vma, lma, offset in SECTION.findall(_objdump(elf, "-h", objdump))
        if int(size, 16)
    ]
    memory = validate_loads(loads, elf.read_bytes(), start, end, page)
    text = next(load for load in loads if load.name == TEXT_SECTION)
    disassembly = _objdump(elf, "-d", objdump)
    reset = _vectors(disassembly, memory, start, text.end)
    if environment != GATEWAY_ENV:
        _interrupt_contract(
            disassembly,
            reset,
            int(config["fota"]["bootloader"]["app_start"]),
            boot=environment == BOOT_ENV,
        )
    return loads, memory


def _build(environment: str, version: int | None = None) -> Path:
    environ = dict(os.environ)
    environ.pop("IWING_FOTA_VERSION", None)
    if version is not None:
        environ["IWING_FOTA_VERSION"] = str(version)
    subprocess.run(["pio", "run", "-e", environment], cwd=ROOT, env=environ, check=True)  # noqa: S603, S607
    return ROOT / ".pio/build" / environment


def _file_info(path: Path) -> dict[str, str | int]:
    data = path.read_bytes()
    return {
        "file": path.name,
        "bytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        "crc32": f"{zlib.crc32(data):08x}",
    }


def _publish_target(
    folder: Path,
    objdump: str,
    environment: str,
    config: dict[str, Any],
    *,
    version: int,
) -> dict[str, Any]:
    is_app = environment in ("receiver_fota", "receiver_fota_v2", "receiver_fota_golden")
    source = _build(environment, version if environment == UPGRADE_ENV else None)
    name = ("golden" if version == 0 else f"tracker-v{version}") if is_app else environment
    elf = Path(shutil.copyfile(source / "firmware.elf", folder / f"{name}.elf"))
    hex_ = Path(shutil.copyfile(source / "firmware.hex", folder / f"{name}.hex"))
    loads, memory = inspect_elf(elf, objdump, environment, config)
    if memory != parse_ihex_image(hex_.read_text()):
        msg = f"{name} ELF/HEX load bytes differ"
        raise ValueError(msg)
    start, end, page = _load_contract(config, environment)
    binary, rounded = image_bytes(memory, start, page)
    files = {extension: _file_info(path) for extension, path in (("elf", elf), ("hex", hex_))}
    if is_app:
        path = folder / f"{name}.bin"
        path.write_bytes(binary)
        files["bin"] = _file_info(path)
    identity = (source / "lora_build_identity.h").read_text().split('"')[1]
    size_tool = str(Path(objdump).with_name("avr-size"))
    sizes = subprocess.check_output([size_tool, "-B", str(elf)], text=True).splitlines()[1].split()  # noqa: S603
    _, profile, interval = fota_config.application_profile(config, version)
    return {
        "build_id": identity,
        "version": version,
        "profile": profile if is_app else None,
        "led_interval_ms": interval if is_app else None,
        "environment": environment,
        "flash_region": [start, end],
        "write_range": [start, start + len(rounded)],
        "flash_bytes": len(memory),
        "image_bytes": len(binary),
        "static_sram_bytes": int(sizes[1]) + int(sizes[2]),
        "loads": [asdict(load) | {"end": load.end} for load in loads],
        "files": files,
    }


def _gateway_image(
    folder: Path, objdump: str, config: dict[str, Any], version: int
) -> dict[str, Any]:
    target = (folder / f"tracker-v{version}.bin").read_bytes()
    fota_config.check_image(target, config)
    fota_config.embed_image(target, version, ROOT / "generated/fota_v2_image.h")
    gateway = _publish_target(folder, objdump, "sender_fota", config, version=version)
    (load,) = (item for item in gateway["loads"] if item["name"] == IMAGE_SECTION)
    elf = (folder / gateway["files"]["elf"]["file"]).read_bytes()
    if (
        load["start"] != config["fota"]["image"]["flash_address"]
        or elf[load["offset"] :][: load["size"]] != target
    ):
        msg = "Gateway linked payload differs from the approved Tracker BIN"
        raise ValueError(msg)
    for extension, file_info in gateway["files"].items():
        old = folder / file_info["file"]
        new = folder / f"gateway-v{version}.{extension}"
        old.rename(new)
        file_info["file"] = new.name
    return gateway


def build_set(campaigns: bool) -> None:
    """Publish a verified manifest after its entire artifact set is available."""
    config = fota_config.load(CONFIG)
    core = Path(os.environ.get("PLATFORMIO_CORE_DIR", str(Path.home() / ".platformio")))
    objdump = str(core / "packages/toolchain-atmelavr/bin/avr-objdump")
    subprocess.run(["python3", "tools/config/fota_config.py"], cwd=ROOT, check=True)  # noqa: S607
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=ARTIFACTS) as temporary:
        folder = Path(temporary)
        applications = {
            str(version): _publish_target(folder, objdump, environment, config, version=version)
            for version, environment in [(0, "receiver_fota_golden"), (1, "receiver_fota")]
            + [(version, "receiver_fota_v2") for version in range(2, 12 if campaigns else 3)]
        }
        if (
            applications["1"]["files"]["bin"]["sha256"]
            == applications["2"]["files"]["bin"]["sha256"]
        ):
            msg = "Tracker V1 and V2 images must differ"
            raise ValueError(msg)
        gateways = {
            str(version): _gateway_image(folder, objdump, config, version)
            for version in [*range(3, 12 if campaigns else 3), 2]
        }
        boot = _publish_target(folder, objdump, "receiver_fota_boot", config, version=0)
        radio = load_radio_profile(ROOT / "config/radio_915.toml")
        manifest = {
            "schema_version": 1,
            "radio_profile": radio["radio"],
            "applications": applications,
            "gateways": gateways,
            "boot": boot,
        }
        for artifact in folder.iterdir():
            artifact.replace(ARTIFACTS / artifact.name)
        temp_manifest = folder / "manifest.json"
        temp_manifest.write_text(json.dumps(manifest, indent=2) + "\n")
        temp_manifest.replace(ARTIFACTS / "manifest.json")


def main() -> None:
    """Run the offline artifact build."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--campaigns", action="store_true", help="also build Tracker and Gateway V3 to V11"
    )
    args = parser.parse_args()
    build_set(args.campaigns)


if __name__ == "__main__":
    main()
