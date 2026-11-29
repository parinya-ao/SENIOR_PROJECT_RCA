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
from tools.fota_backup import BACKUP_ROOT, baseline
from tools.fota_hil import BASELINE, OUTSIDE, authorize, digest, program_range

LAB_HEX = ROOT / "lab/sd_lab/.pio/build/sd_lab/firmware.hex"
ROLE = "receiver"


def lab_row(
    path: Path, page_bytes: int, flash_bytes: int, state: Mapping[str, str]
) -> dict[str, Any]:
    """Describe the lab HEX as a page-rounded write at the start of Flash on a backed-up board."""
    data = path.read_bytes()
    memory = parse_intel_hex(data.decode("ascii"))
    end = -(-(max(memory) + 1) // page_bytes) * page_bytes
    return {
        "write_range": [0, end],
        "flash_region": [0, flash_bytes],
        "files": {"hex": {"file": path.name, "sha256": hashlib.sha256(data).hexdigest()}},
        BASELINE: dict(state),
    }


def lab_plan(path: Path = LAB_HEX, root: Path = BACKUP_ROOT) -> Mapping[str, Any]:
    """Return every fact an approval of the lab write covers, bound to the backed-up board state."""
    contract = load_contract(ROOT)
    serial = load_hardware_registry()[DeviceRole.TRACKER].serial_number.hex()
    row = lab_row(
        path, contract.geometry.page_bytes, contract.geometry.flash_bytes, baseline(root, serial)
    )
    first, end = row["write_range"]
    backed_up = (root / serial / "flash.bin").read_bytes()
    row[BASELINE][OUTSIDE] = hashlib.sha256(backed_up[:first] + backed_up[end:]).hexdigest()
    return {
        "role": ROLE,
        "serial": serial,
        "write": row["write_range"],
        "erase": {
            "scope": "pages",
            "first_page": first // contract.geometry.page_bytes,
            "last_page": end // contract.geometry.page_bytes - 1,
            "chip_erase": False,
        },
        BASELINE: row[BASELINE],
        "image_sha256": row["files"]["hex"]["sha256"],
        "operations": ["page-scoped erase and write of the SD probe image", "read-only readback"],
        "writes": [],
        "protected": ["fuses", "eeprom", "userrow", "lock", "flash outside the write range"],
    }


def flash_lab(
    emit: Emit, approval: str | None, path: Path = LAB_HEX, root: Path = BACKUP_ROOT
) -> str:
    """Write the lab image after the exact plan is approved and return the plan digest."""
    plan = lab_plan(path, root)
    authorize(approval, dict(plan))
    contract = load_contract(ROOT)
    row = lab_row(path, contract.geometry.page_bytes, contract.geometry.flash_bytes, plan[BASELINE])
    program_range(emit, ROLE, row, "lab", path.parent)
    return digest(dict(plan))
