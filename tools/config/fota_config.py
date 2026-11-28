"""Render FOTA constants from config/config.toml."""

import argparse
import hashlib
import re
import sys
import tomllib
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
CRC_FIELD = "packet_crc16"
MAX_PAYLOAD_LENGTH = 255
FUSE_MAX = 0xFF
BOOTLOADER = "bootloader"
SD_SECTOR_BYTES = 512
MAX_VERSION = 0xFFFFFFFF
MAX_UINT8 = 0xFF
EXPORT_LINES = 3
CODING_RATE = "coding_rate"
WIDTHS = {"uint8": 1, "uint16": 2, "uint32": 4}
CPP_TYPES = {1: "uint8_t", 2: "uint16_t", 4: "uint32_t"}


def _name(text: str) -> str:
    return "".join(part.capitalize() for part in text.split("_"))


def _width(kind: str, sizes: dict[str, int]) -> int:
    if kind in WIDTHS:
        return WIDTHS[kind]
    match = re.fullmatch(r"bytes\[(\w+)\]", kind)
    if match is None:
        raise ValueError(f"unsupported field type: {kind}")
    token = match.group(1)
    return int(token) if token.isdigit() else sizes[token]


def _emit(lines: list[str], name: str, value: int | bool, kind: str) -> None:
    if isinstance(value, bool):
        lines.append(f"inline constexpr bool k{name} = {str(value).lower()};")
    else:
        lines.append(f"inline constexpr {kind} k{name} = {value}U;")


def _layout(
    lines: list[str], layout: str, fields: list[dict[str, Any]], sizes: dict[str, int]
) -> int:
    offset = 0
    for field in fields:
        width = _width(field["type"], sizes)
        if field["name"] != CRC_FIELD:
            _emit(lines, f"{_name(layout)}{_name(field['name'])}Offset", offset, "uint16_t")
        else:
            _emit(lines, f"{_name(layout)}CrcCoveredSize", offset, "uint16_t")
        offset += width
    _emit(lines, f"{_name(layout)}Size", offset, "uint16_t")
    return offset


def _auth(lines: list[str], config: dict[str, Any], header: list[dict[str, Any]]) -> None:
    types = {field["name"]: field["type"] for field in header}
    offset = 0
    for name in config["protocol"]["authentication"]["metadata"]:
        _emit(lines, f"AuthMetadata{_name(name)}Offset", offset, "uint16_t")
        offset += WIDTHS[types[name]]
    _emit(lines, "AuthMetadataSize", offset, "uint16_t")


def _crc(lines: list[str], prefix: str, crc: dict[str, Any], kind: str) -> None:
    _emit(lines, f"{prefix}Polynomial", crc["polynomial"], kind)
    _emit(lines, f"{prefix}Initial", crc["initial"], kind)
    _emit(lines, f"{prefix}XorOutput", crc["xor_output"], kind)
    _emit(lines, f"{prefix}Check", crc["check"], kind)
    _emit(lines, f"{prefix}ReflectInput", crc["reflect_input"], "bool")
    _emit(lines, f"{prefix}ReflectOutput", crc["reflect_output"], "bool")


def _geometry(config: dict[str, Any]) -> dict[str, int]:
    protocol = config["protocol"]
    chunk, page, window = (
        protocol["chunk_size"],
        config["flash"]["page_bytes"],
        protocol["window_size"],
    )
    if not 0 < chunk <= MAX_PAYLOAD_LENGTH or page % chunk or window not in (1, page // chunk):
        raise ValueError("invalid chunk, page or window geometry")
    tag = next(f for f in protocol["layouts"]["header"] if f["name"] == "image_hmac_sha256")
    return {
        "chunk_size": chunk,
        "feedback_bitmap_size": (window + 7) // 8,
        "fragments_per_page": page // chunk,
        "hmac_tag_size": _width(tag["type"], {}),
    }


def _scalars(lines: list[str], config: dict[str, Any], sizes: dict[str, int]) -> None:
    protocol = config["protocol"]
    _emit(lines, "ProtocolVersion", protocol["version"], "uint8_t")
    _emit(lines, "ChunkSizeBytes", protocol["chunk_size"], "uint16_t")
    _emit(lines, "WindowSize", protocol["window_size"], "uint16_t")
    lines.append("inline constexpr uint16_t kPageSizeBytes = kFlashPageBytes;")
    _emit(lines, "FragmentsPerPage", sizes["fragments_per_page"], "uint16_t")
    _emit(lines, "FeedbackBitmapSize", sizes["feedback_bitmap_size"], "uint16_t")
    _emit(lines, "HmacTagSize", sizes["hmac_tag_size"], "uint16_t")
    for key, value in protocol["codes"].items():
        _emit(lines, _name(key), value, "uint8_t" if value <= MAX_UINT8 else "uint16_t")
    for key, value in protocol["packet_ids"].items():
        _emit(lines, f"{_name(key)}PacketType", value, "uint8_t")
    _crc(lines, "Crc16", protocol["crc16"], "uint16_t")
    _crc(lines, "Crc32", protocol["crc32"], "uint32_t")


def _policy(lines: list[str], config: dict[str, Any]) -> None:
    _emit(lines, "DebugEnabled", config["debug"]["enabled"], "bool")
    for role, kind in (
        ("sender", "uint8_t"),
        ("receiver", "uint32_t"),
        (BOOTLOADER, "uint32_t"),
        ("timing", "uint32_t"),
        ("control", "uint32_t"),
        ("image", "uint32_t"),
        ("storage", "uint32_t"),
        ("application", "uint32_t"),
    ):
        for key, value in config["fota"][role].items():
            if role == BOOTLOADER and key in ("boot_pages", "code_pages", "app_start", "app_end"):
                continue
            name = _name(key) if key.startswith("app_") else f"{_name(role)}{_name(key)}"
            _emit(lines, name, value, kind)


def _airtime_ms(length: int, radio: dict[str, Any]) -> int:
    sf = radio["spreading_factor"]
    numerator = 8 * length - 4 * sf + 28 + 16 * radio["crc_enabled"] - 20 * radio["implicit_header"]
    blocks = max(0, -(-numerator // (4 * sf)))
    symbols = 4 * (radio["preamble_symbols"] + 8 + blocks * int(radio["coding_rate"][-1])) + 17
    return int(-(-(symbols * (1 << sf) * 1000) // (4 * radio["bandwidth_hz"])))


def render(config: dict[str, Any]) -> str:
    """Return the C++ constants header."""
    sizes = _geometry(config)
    lines: list[str] = []
    _scalars(lines, config, sizes)
    layouts = config["protocol"]["layouts"]
    for layout, fields in layouts.items():
        length = _layout(lines, layout, fields, sizes)
        if layout == "header":
            sizes["header_size"] = length
        if layout in ("data", "feedback"):
            airtime_ms = _airtime_ms(length + 4, config["radio"])
            if airtime_ms > config["fota"]["timing"][f"{layout}_airtime_ms"]:
                raise ValueError(f"{layout} airtime budget excludes complete radio frame")
    _auth(lines, config, layouts["header"])
    _policy(lines, config)
    for name, value in config["eeprom"].items():
        _emit(lines, f"Eeprom{_name(name)}", value, "uint16_t")
    for name, value in config["radio"].items():
        encoded = int(value.split("/")[1]) if name == CODING_RATE else value
        _emit(lines, f"Radio{_name(name)}", encoded, "uint32_t")
    body = "\n".join(lines)
    return (
        provenance(config)
        + "#ifndef FOTA_PROTOCOL_CONSTANTS_H_\n#define FOTA_PROTOCOL_CONSTANTS_H_\n\n"
        '#include <stdint.h>\n#include "fota_memory_layout.h"\n\nnamespace fota::config {\n\n'
        f"{body}\n\n}}  // namespace fota::config\n\n#endif\n"
    )


def _export_body(path: Path) -> tuple[bytes, bytes]:
    """Return the canonical bytes and fingerprint carried by one exported file."""
    marker = b"# Source SHA256"
    lines = path.read_bytes().split(b"\n", 3)
    if len(lines) != EXPORT_LINES + 1 or not lines[2].startswith(marker):
        raise ValueError("FOTA configuration must be exported from Simulation")
    return lines[3], lines[2].split(b": ", 1)[1]


def load(path: Path) -> dict[str, Any]:
    """Read both exported canonical files and derive byte ranges from the MCU geometry."""
    constraint_path = path.with_name("constraint.toml")
    config_bytes, fingerprint = _export_body(path)
    constraint_bytes, other = _export_body(constraint_path)
    if (
        fingerprint != other
        or hashlib.sha256(config_bytes + constraint_bytes).hexdigest().encode() != fingerprint
    ):
        raise ValueError("edited FOTA export; regenerate from Simulation")
    config = tomllib.loads(config_bytes.decode())
    constraint = tomllib.loads(constraint_bytes.decode())
    config["source_sha256"] = fingerprint.decode("ascii")
    page = constraint["flash"]["page_bytes"]
    flash = constraint["flash"]["bytes"]
    receiver, gateway = constraint["roles"]["receiver"], constraint["roles"]["gateway"]
    config["hardware"] = {
        "flash_bytes": flash,
        "flash_page_bytes": page,
        "eeprom_bytes": constraint["eeprom"]["bytes"],
    }
    config["radio"] = constraint["radio"]
    boot = config["fota"]["bootloader"]
    boot.update(boot_pages=receiver["boot_pages"], code_pages=receiver["code_pages"])
    boot_bytes = boot["boot_pages"] * page
    if (
        not 0 < boot["boot_pages"] <= FUSE_MAX
        or not 0 < boot_bytes < flash
        or boot["code_pages"] != 0
    ):
        msg = "invalid FOTA BOOT or APPCODE geometry"
        raise ValueError(msg)
    boot.update(app_start=boot_bytes, app_end=flash)
    config["fota"]["image"] = {"flash_address": gateway["embedded_image_address"]}
    config["flash"] = {
        "page_bytes": page,
        "gateway_end": gateway["embedded_image_end_exclusive"],
    }
    storage = config["fota"]["storage"] = dict(constraint["sd"])
    sector = storage["sector_bytes"]
    if (
        sector != SD_SECTOR_BYTES
        or not 1 <= storage["raw_partition_type"] <= FUSE_MAX
        or storage["raw_partition_type"] in (0x0B, 0x0C)
    ):
        msg = "invalid FOTA raw storage geometry or partition type"
        raise ValueError(msg)
    capacity = flash - boot_bytes
    slot = ((capacity + sector - 1) // sector) * sector
    storage.update(
        stage_base_offset=0,
        golden_base_offset=slot,
        extent=2 * slot,
        slot_bytes=slot,
        max_firmware_bytes=capacity,
        raw_lba=config["sd"]["fat_start_lba"] + config["sd"]["fat_sectors"],
        golden_lba=config["sd"]["fat_start_lba"] + config["sd"]["fat_sectors"] + slot // sector,
    )
    return config


def provenance(config: dict[str, Any], prefix: str = "//") -> str:
    """Identify the canonical source and reproducible generator."""
    return (
        f"{prefix} GENERATED; DO NOT EDIT. Source: POC_protocol_FOTA/config/config.toml\n"
        f"{prefix} Generator: tools/config/fota_config.py\n"
        f"{prefix} Source SHA256: {config['source_sha256']}\n"
    )


def render_memory(config: dict[str, Any]) -> str:
    """Render the single physical memory contract shared by both receiver roles."""
    hardware = config["hardware"]
    boot = config["fota"]["bootloader"]
    return provenance(config) + (
        "#ifndef FOTA_MEMORY_LAYOUT_H_\n#define FOTA_MEMORY_LAYOUT_H_\n\n"
        f"#define FOTA_FLASH_BYTES {hardware['flash_bytes']}UL\n"
        f"#define FOTA_FLASH_PAGE_BYTES {hardware['flash_page_bytes']}U\n"
        f"#define FOTA_EEPROM_BYTES {hardware['eeprom_bytes']}U\n"
        f"#define FOTA_BOOT_PAGES {boot['boot_pages']}U\n"
        f"#define FOTA_CODE_PAGES {boot['code_pages']}U\n"
        "#define FOTA_BOOT_BYTES (FOTA_BOOT_PAGES * FOTA_FLASH_PAGE_BYTES)\n"
        "#define FOTA_APP_START FOTA_BOOT_BYTES\n"
        "#define FOTA_APP_END FOTA_FLASH_BYTES\n"
        "#define FOTA_APP_BYTES (FOTA_FLASH_BYTES - FOTA_BOOT_BYTES)\n\n"
        "#ifdef __cplusplus\n#include <stdint.h>\nnamespace fota::config {\n"
        "inline constexpr uint32_t kFlashBytes = FOTA_FLASH_BYTES;\n"
        "inline constexpr uint16_t kFlashPageBytes = FOTA_FLASH_PAGE_BYTES;\n"
        "inline constexpr uint32_t kBootBytes = FOTA_BOOT_BYTES;\n"
        "inline constexpr uint32_t kAppStart = FOTA_APP_START;\n"
        "inline constexpr uint32_t kAppEnd = FOTA_APP_END;\n"
        "inline constexpr uint32_t kAppBytes = FOTA_APP_BYTES;\n"
        "inline constexpr uint8_t kBootloaderBootPages = FOTA_BOOT_PAGES;\n"
        "inline constexpr uint8_t kBootloaderCodePages = FOTA_CODE_PAGES;\n"
        "inline constexpr uint16_t kAppPages = kAppBytes / kFlashPageBytes;\n"
        "static_assert(kAppStart == kBootBytes);\n"
        "static_assert(kAppStart + kAppBytes == kFlashBytes);\n"
        "static_assert(kAppBytes % kFlashPageBytes == 0U);\n"
        "}  // namespace fota::config\n#endif\n#endif\n"
    )


def render_layout(base: str, config: dict[str, Any], *, application: bool = False) -> str:
    """Return the FOTA receiver board layout for the selected section."""
    values = {
        "FLASH_BYTES": "FOTA_FLASH_BYTES",
        "FLASH_PAGE_BYTES": "FOTA_FLASH_PAGE_BYTES",
        "EEPROM_BYTES": "FOTA_EEPROM_BYTES",
        "BOOTSIZE_PAGES": "FOTA_BOOT_PAGES",
        "CODESIZE_PAGES": "FOTA_CODE_PAGES",
        "IMAGE_START": "FOTA_APP_START" if application else "0U",
        "IMAGE_END": "FOTA_APP_END" if application else "FOTA_BOOT_BYTES",
    }
    for name, value in values.items():
        base, count = re.subn(
            rf"#define LORA_{name} \d+(?:UL|U)?\b", f"#define LORA_{name} {value}", base
        )
        if count != 1:
            msg = f"missing or duplicate board layout field: {name}"
            raise ValueError(msg)
    base = provenance(config) + '#include "fota_memory_layout.h"\n' + base
    return (
        base.replace("LORA_IMAGE_SECTION_BOOT", "LORA_IMAGE_SECTION_APPCODE")
        if application
        else base
    )


def render_ini(config: dict[str, Any]) -> str:
    """Return PlatformIO settings parsed before its pre-build hook."""
    boot = config["fota"]["bootloader"]
    return (
        provenance(config, ";") + "[fota_layout]\n"
        f"app_start = {boot['app_start']:#x}\n"
        f"bootsize = {boot['boot_pages']:#04x}\n"
        f"codesize = {boot['code_pages']:#04x}\n"
    )


def application_profile(
    config: dict[str, Any], default: int, override: str | None = None
) -> tuple[int, str, int]:
    """Resolve normal versions to one of the two LED profiles."""
    version = default if override is None else int(override)
    if version < 0 or version > MAX_VERSION or (default != 0 and version == 0):
        msg = "invalid FOTA application version"
        raise ValueError(msg)
    if version == 0:
        return 0, "golden", 0
    profile = "slow" if version % 2 else "fast"
    return version, profile, int(config["fota"]["application"][f"{profile}_interval_ms"])


def render_image(size: int, version: int, binary: str) -> str:
    """Return the Sender image header that links the binary into its flash section."""
    section = '.section .fota_image,\\"a\\",@progbits'
    incbin = f'.incbin \\"{binary}\\"'
    return (
        "// Generated by tools/config/fota_config.py --embed-image.\n"
        "#ifndef FOTA_V2_IMAGE_H_\n#define FOTA_V2_IMAGE_H_\n\n#include <stdint.h>\n\n"
        f"inline constexpr uint32_t kFotaImageSize = {size}U;\n"
        f"inline constexpr uint32_t kFotaImageVersion = {version}U;\n"
        f'asm("{section}\\n.global kFotaImage\\nkFotaImage:\\n{incbin}\\n.text\\n");\n\n'
        "#endif\n"
    )


def check_image(data: bytes, config: dict[str, Any]) -> None:
    """Reject images that cannot fit the application range or the Sender window."""
    boot = config["fota"]["bootloader"]
    address = config["fota"]["image"]["flash_address"]
    if (
        not 0 < len(data) <= boot["app_end"] - boot["app_start"]
        or address + len(data) > config["flash"]["gateway_end"]
    ):
        msg = "image does not fit the Sender flash window"
        raise ValueError(msg)


def embed_image(data: bytes, version: int, output: Path) -> None:
    """Write the deterministic Gateway linker input and its declaration."""
    binary = output.with_suffix(".bin")
    binary.write_bytes(data)
    output.write_text(render_image(len(data), version, binary.relative_to(ROOT).as_posix()))


def main() -> int:
    """Write or check the generated header."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=ROOT / "config/config.toml")
    parser.add_argument("--output", type=Path, default=ROOT / "generated/protocol_constants.h")
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--embed-image", type=Path)
    parser.add_argument("--image-version", type=int, default=2)
    parser.add_argument("--image-output", type=Path, default=ROOT / "generated/fota_v2_image.h")
    args = parser.parse_args()
    try:
        config = load(args.config)
        board = (ROOT / "include/generated/lora_receiver_board.h").read_text()
        outputs = {
            ROOT / "generated/fota_memory_layout.h": render_memory(config),
            args.output: render(config),
            ROOT / "generated/fota_platformio.ini": render_ini(config),
            ROOT / "generated/fota_layout/boot/generated/lora_receiver_board.h": render_layout(
                board, config
            ),
            ROOT / "generated/fota_layout/app/generated/lora_receiver_board.h": render_layout(
                board, config, application=True
            ),
        }
        if args.embed_image is not None:
            data = args.embed_image.read_bytes()
            check_image(data, config)
            embed_image(data, args.image_version, args.image_output)
            return 0
        if args.check:
            layout_root = ROOT / "generated/fota_layout"
            unexpected = set(layout_root.rglob("lora_receiver_board.h")) - outputs.keys()
            if unexpected:
                for path in sorted(unexpected):
                    print(f"obsolete FOTA layout header: {path}", file=sys.stderr)
                return 1
            return (
                0
                if all(
                    path.exists() and path.read_text() == content
                    for path, content in outputs.items()
                )
                else 1
            )
        for path, content in outputs.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            if not path.exists() or path.read_text() != content:
                path.write_text(content)
    except (KeyError, ValueError, OSError) as exc:
        print(f"invalid configuration: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
