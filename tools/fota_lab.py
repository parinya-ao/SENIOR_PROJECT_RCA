"""Lab-only Receiver image: digest-gated, page-scoped write of the SD probe firmware."""

import hashlib
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from tools.adapters.commands import ROOT, Emit
from tools.contract.loader import load_contract
from tools.device_detection.evidence import DeviceRole
from tools.device_detection.hardware_registry import load_hardware_registry
from tools.firmware.adapters.intel_hex import parse_intel_hex
from tools.fota_hil import authorize, digest, program_range

LAB_HEX = ROOT / "lab/sd_lab/.pio/build/sd_lab/firmware.hex"
ROLE = "receiver"


def lab_row(path: Path, page_bytes: int, flash_bytes: int) -> dict[str, Any]:
    """Describe the lab HEX as a page-rounded write at the start of Flash."""
    data = path.read_bytes()
    memory = parse_intel_hex(data.decode("ascii"))
    end = -(-(max(memory) + 1) // page_bytes) * page_bytes
    return {
        "write_range": [0, end],
        "flash_region": [0, flash_bytes],
        "files": {"hex": {"file": path.name, "sha256": hashlib.sha256(data).hexdigest()}},
    }


def lab_plan(path: Path = LAB_HEX) -> Mapping[str, Any]:
    """Return every fact an approval of the lab write covers."""
    contract = load_contract(ROOT)
    row = lab_row(path, contract.geometry.page_bytes, contract.geometry.flash_bytes)
    serial = load_hardware_registry()[DeviceRole.TRACKER].serial_number.hex()
    return {
        "role": ROLE,
        "serial": serial,
        "write": row["write_range"],
        "image_sha256": row["files"]["hex"]["sha256"],
        "operations": ["page-scoped erase and write of the SD probe image", "read-only readback"],
        "writes": [],
        "protected": ["fuses", "eeprom", "userrow", "lock", "flash outside the write range"],
    }


def flash_lab(emit: Emit, approval: str | None, path: Path = LAB_HEX) -> str:
    """Write the lab image after the exact plan is approved and return the plan digest."""
    plan = lab_plan(path)
    authorize(approval, dict(plan))
    contract = load_contract(ROOT)
    row = lab_row(path, contract.geometry.page_bytes, contract.geometry.flash_bytes)
    program_range(emit, ROLE, row, "lab", path.parent)
    return digest(dict(plan))
