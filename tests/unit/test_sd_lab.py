"""Run the SD lab's hardware-independent contracts with the pinned host compiler."""

from pathlib import Path
from subprocess import run

ROOT = Path(__file__).resolve().parents[2]


def test_power_and_fatfs_contracts(tmp_path: Path) -> None:
    """Exercise shared-bus sequencing and FatFs I/O through their public entry points."""
    executable = tmp_path / "sd-lab"
    run(  # noqa: S603 -- fixed tool and arguments
        [  # noqa: S607 -- pinned compiler from the Mise toolchain
            "clang++",
            "-std=c++17",
            "-nostdlib++",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-DF_CPU=4000000UL",
            "-Itests/fota/sd_lab_fakes",
            "-Ilab/sd_lab/src",
            "-Istable_lib/fatfs",
            "tests/fota/sd_lab_test.cpp",
            "stable_lib/fatfs/diskio_avr128da28.cpp",
            "-o",
            str(executable),
        ],
        cwd=ROOT,
        check=True,
    )
    run([str(executable)], check=True)  # noqa: S603 -- binary compiled above
