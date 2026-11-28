"""Post-link verification of one ELF against the canonical Flash contract."""

from pathlib import Path

from tools.contract.loader import load_contract
from tools.firmware.linked import Target, inspect_elf


def verify(root: Path, environment: str, elf: Path, objdump: str) -> str:
    """Fail the build when the linked image violates its region or vector contract."""
    image = inspect_elf(elf, objdump, Target(environment), load_contract(root))
    return (
        f"FOTA {environment}: {len(image.memory)} flash load bytes in "
        f"{len(image.loads)} sections within 0x{image.start:X}..0x{image.end:X}"
    )
