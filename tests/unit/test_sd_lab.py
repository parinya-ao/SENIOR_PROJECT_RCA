"""Run the SD stack's hardware-independent contracts with the pinned host compiler."""

import os
from pathlib import Path
from subprocess import run

ROOT = Path(__file__).resolve().parents[2]
POC_ROOT = Path(os.environ.get("POC_ROOT", ROOT.parent / "POC_protocol_FOTA"))
FATFS_SOURCE = "third_party/libraries/fatfs/source"
CXX = [
    "clang", "--driver-mode=g++", "-g", "-fsanitize=address,undefined", "-std=c++17",
    "-Wall", "-Wextra", "-Werror", "-fno-exceptions", "-fno-rtti", "-fno-threadsafe-statics",
    "-DF_CPU=4000000UL", "-Itests/fota/sd_lab_fakes", "-Itests/fota", "-Ilab/sd_lab/src",
    "-Istable_lib/fatfs", f"-I{FATFS_SOURCE}", "-Istable_lib/core",
]  # fmt: skip
CC = ["clang", "-c", "-g", "-std=c11", "-fsanitize=address,undefined", "-w"]
DRIVER = ["stable_lib/fatfs/diskio_avr128da28.cpp", "stable_lib/core/byte_codec.cpp"]
CAMPAIGN_BYTES = 12544
VERIFY_POC = f"""
import sys
from pathlib import Path
from simulation.sd_disk import DiskImage
from simulation.sd_fat import FatCard

with DiskImage(Path(sys.argv[1])) as disk:
    disk.initialize()
    with FatCard(disk) as card:
        card.mount()
        assert card.size("SDTEST.BIN") == {CAMPAIGN_BYTES}
        with card.open("SDTEST.BIN") as handle:
            data = handle.read({CAMPAIGN_BYTES})
assert len(data) == {CAMPAIGN_BYTES}
assert all(byte == ((i * 29) ^ (i >> 8)) & 0xFF for i, byte in enumerate(data))
print("POC read-back {CAMPAIGN_BYTES}/{CAMPAIGN_BYTES}")
"""
FORMAT_POC = """
import sys
from pathlib import Path
from simulation.sd_disk import DiskImage
from simulation.sd_fat import FatCard

DiskImage.create(Path(sys.argv[1]))
with DiskImage(Path(sys.argv[1])) as disk:
    disk.initialize()
    with FatCard(disk) as card:
        card.format()
"""


def _build(tmp_path: Path, name: str, sources: list[str], *flags: str) -> Path:
    """Compile and link one host test executable."""
    executable = tmp_path / name
    run([*CXX, *flags, *sources, "-o", str(executable)], cwd=ROOT, check=True)  # noqa: S603
    return executable


def _poc(tmp_path: Path, script: str, image: Path) -> None:
    """Run a script inside the reference repository's own environment."""
    python = POC_ROOT / ".venv/bin/python"
    assert python.exists(), f"reference environment missing: {python}"
    run(  # noqa: S603 -- interpreter owned by the reference checkout
        [str(python), "-c", script, str(image)],
        cwd=POC_ROOT,
        env={"PYTHONPATH": "src", "PATH": os.environ["PATH"]},
        check=True,
    )


def test_power_and_fatfs_contracts(tmp_path: Path) -> None:
    """Exercise shared-bus sequencing and FatFs I/O through their public entry points."""
    run([str(_build(tmp_path, "sd-lab", ["tests/fota/sd_lab_test.cpp", *DRIVER]))], check=True)  # noqa: S603


def test_sd_link_serves_sectors_through_the_mailbox(tmp_path: Path) -> None:
    """The on-board raw sector service: bounded writes, CRC-checked, verified by readback."""
    sources = [
        "tests/fota/sd_link_test.cpp",
        "stable_lib/crc/crc32.cpp",
        "stable_lib/crc/crc16.cpp",
    ]
    run([str(_build(tmp_path, "sd-link", sources, "-Isrc", "-Istable_lib/crc"))], check=True)  # noqa: S603


def test_sd_transport_does_not_require_application_debug_configuration(tmp_path: Path) -> None:
    """The lab must send UPDI frames even without the production configuration header."""
    executable = _build(
        tmp_path,
        "sd-transport",
        ["tests/fota/debug_test.cpp", "src/shared/debug/debug.cpp"],
        "-DIW_DEBUG_REQUIRED",
        "-Isrc",
        "-Istable_lib/updi_uart",
    )
    run([str(executable)], check=True)  # noqa: S603


def test_sd_protocol_through_diskio(tmp_path: Path) -> None:
    """Drive the production SD driver through diskio against a card that speaks SPI mode."""
    executable = _build(
        tmp_path, "sd-card", ["tests/fota/sd_card_test.cpp", *DRIVER], "-DFATFS_SD_LAB_TRACE"
    )
    run([str(executable)], check=True)  # noqa: S603


def test_raw_storage_contracts(tmp_path: Path) -> None:
    """RawStorage propagates every card failure and survives a simulated reset."""
    executable = _build(
        tmp_path,
        "raw-storage",
        ["tests/fota/raw_storage_test.cpp", "stable_lib/storage/raw-storage.cpp"],
        "-Itests/fota/raw_fakes",
        "-Istable_lib/storage",
    )
    run([str(executable)], check=True)  # noqa: S603


def test_real_fatfs_matches_reference_card(tmp_path: Path) -> None:
    """Real FatFs and the real driver write SDTEST.BIN that the reference implementation reads."""
    objects = []
    for source in ("ff", "ffunicode"):
        obj = tmp_path / f"{source}.o"
        run(  # noqa: S603 -- fixed arguments
            [*CC, "-Istable_lib/fatfs", f"{FATFS_SOURCE}/{source}.c", "-o", str(obj)],
            cwd=ROOT,
            check=True,
        )
        objects.append(str(obj))
    executable = _build(
        tmp_path, "sd-fatfs", ["tests/fota/sd_fatfs_test.cpp", *DRIVER, *objects],
        "-DFATFS_SD_LAB_TRACE",
    )  # fmt: skip
    blank, written = tmp_path / "blank.img", tmp_path / "written.img"
    _poc(tmp_path, FORMAT_POC, blank)
    run([str(executable), str(blank), str(written)], check=True)  # noqa: S603
    _poc(tmp_path, VERIFY_POC, written)
