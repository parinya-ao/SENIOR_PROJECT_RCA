"""Compile and run the FOTA host C++ tests under ASan and UBSan with strict warnings."""

import os
import subprocess
import tempfile
from collections.abc import Sequence
from pathlib import Path

from tools.core.errors import FirmwareError
from tools.fota_media import image_header

ROOT = Path(__file__).resolve().parents[2]
ARTIFACTS = Path(os.environ.get("FOTA_ARTIFACTS_DIR", ROOT / "artifacts/fota"))
COMMON = [
    "--driver-mode=g++", "-std=c++17", "-g", "-fsanitize=address,undefined",
    "-fno-omit-frame-pointer", "-DLORA_ROLE_RECEIVER=1", "-Igenerated", "-Isrc",
    "-Istable_lib", "-Istable_lib/core", "-Istable_lib/crc", "-Istable_lib/avr128da28",
    "-Ithird_party/libraries/sha256", "-Istable_lib/updi_uart", "-Itests/fota",
]  # fmt: skip
STRICT = [
    "-Wall", "-Wextra", "-Wpedantic", "-Wconversion", "-Wsign-conversion", "-Wshadow",
    "-Wswitch-enum", "-Wformat=2", "-Wundef", "-Werror",
]  # fmt: skip
RELAXED = ["-Wall", "-Wextra"]
LIBS = [
    "stable_lib/crc/crc16.cpp", "stable_lib/crc/crc32.cpp", "stable_lib/core/byte_codec.cpp",
    "third_party/libraries/sha256/SHA256.cpp", "third_party/libraries/sha256/Hash.cpp",
    "third_party/libraries/sha256/Crypto.cpp",
]  # fmt: skip
SHARED_FILES = [
    f"src/shared/fota/{name}.cpp" for name in ("model", "packet", "authentication", "control")
]
STORE = [
    "src/shared/fota/journal.cpp",
    "src/shared/fota/slot_record.cpp",
    "tests/fota/fake_eeprom.cpp",
]
SENDER = "src/sender/fota_sender.cpp"
RECEIVER = "src/receiver/app/fota_receiver.cpp"
BOOT = "src/receiver/bootloader/fota_boot.cpp"
# Test name -> extra sources besides tests/fota/<name>_test.cpp, the shared FOTA core and libs.
EXTRA: dict[str, list[str]] = {
    "config": [], "partition": ["stable_lib/core/byte_codec.cpp"], "led": [], "rail": [],
    "zone": [], "sd_roundtrip": [], "updi_block": [], "gateway_led": [],
    "model": ["src/shared/fota/model.cpp"],
    "policy": [], "debug": ["src/shared/debug/debug.cpp"], "packet": [], "authentication": [],
    "control": [], "journal": ["src/shared/fota/journal.cpp", "tests/fota/fake_eeprom.cpp"],
    "sender": [SENDER], "receiver": [RECEIVER], "boot": [BOOT],
    "sender_store": ["src/sender/sender_store.cpp", *STORE], "slot_record": STORE,
    "staging": [],
    "e2e": ["tests/fota/e2e_eeprom.cpp", "src/shared/fota/journal.cpp",
            "src/shared/fota/slot_record.cpp", SENDER, "src/sender/sender_store.cpp",
            RECEIVER, BOOT],
}  # fmt: skip
NO_CORE = frozenset(
    {
        "config",
        "partition",
        "led",
        "rail",
        "zone",
        "sd_roundtrip",
        "updi_block",
        "gateway_led",
        "model",
        "policy",
        "debug",
    }
)
ALL = tuple(EXTRA)
NEGATIVE = tuple(
    name
    for name in ALL
    if name not in ("config", "led", "rail", "zone", "sd_roundtrip", "updi_block", "gateway_led")
)
DEVICE_KEY = bytes.fromhex("37a7a0fbf7f11bc1ef0362c9c7b0b7a06e87c2b9b664d3fdb6a3b3a1e72db64b")
EXPECTED_VERSION = 2
ARTIFACT_TEST = "e2e"
# Setting this to a directory builds with gcc --coverage instead of clang sanitizers and writes a
# gcov branch report for src/ there (clang 23 profiles are not readable by the system llvm-cov).
COVERAGE_DIR = os.environ.get("FOTA_COVERAGE_DIR")


def _sources(name: str) -> list[str]:
    core = [] if name in NO_CORE else [*SHARED_FILES, *LIBS]
    return [f"tests/fota/{name}_test.cpp", *EXTRA[name], *core]


def _object(source: str, work: Path) -> Path:
    obj = work / (source.replace("/", "_") + ".o")
    if obj.exists():
        return obj
    relaxed = source.startswith(
        ("stable_lib/", "third_party/", "tests/fota/fake_", "tests/fota/e2e_eeprom")
    )
    flags = RELAXED if relaxed else STRICT
    if COVERAGE_DIR:
        gcc_common = [flag for flag in COMMON if not flag.startswith(("--driver", "-fsanitize"))]
        compile_command = ["g++", *gcc_common, "--coverage", "-O0", "-c", source, "-o", str(obj)]
    else:
        compile_command = ["clang", *COMMON, *flags, "-c", source, "-o", str(obj)]
    subprocess.run(compile_command, cwd=ROOT, check=True)  # noqa: S603
    return obj


def _build(name: str, work: Path) -> Path:
    objects = [str(_object(source, work)) for source in _sources(name)]
    binary = work / name
    if COVERAGE_DIR:
        link = ["g++", "--coverage", *objects, "-o", str(binary)]
    else:
        link = [
            "clang",
            "--driver-mode=g++",
            "-fsanitize=address,undefined",
            *objects,
            "-o",
            str(binary),
        ]
    subprocess.run(link, cwd=ROOT, check=True)  # noqa: S603
    return binary


def build_e2e(work: Path) -> Path:
    """Build the native end-to-end harness with the host test toolchain."""
    return _build(ARTIFACT_TEST, work)


def _run(name: str, work: Path, arguments: Sequence[str]) -> None:
    binary = _build(name, work)
    subprocess.run([str(binary), *arguments], cwd=ROOT, check=True)  # noqa: S603
    print(f"PASS {name}")


def _artifact_arguments(work: Path) -> list[str]:
    first, second = (ARTIFACTS / f"receiver-v{version}.bin" for version in (1, 2))
    if not first.exists() or not second.exists():
        msg = "receiver-v1.bin and receiver-v2.bin are required; run `python -m tools build`"
        raise FirmwareError(msg)
    header = work / "header.bin"
    header.write_bytes(image_header(second.read_bytes(), DEVICE_KEY, EXPECTED_VERSION))
    return [str(first), str(second), str(header)]


def run(*, negative: bool = False, artifacts: bool = False) -> int:
    """Run the selected host tests; return how many passed. Any failure raises."""
    names = NEGATIVE if negative else ALL
    with tempfile.TemporaryDirectory() as directory:
        work = Path(directory)
        arguments = _artifact_arguments(work) if artifacts else []
        for name in names:
            _run(name, work, arguments if name == ARTIFACT_TEST else [])
        if COVERAGE_DIR:
            _coverage(work)
    print(f"FOTA host tests passed: {len(names)}")
    return len(names)


def _coverage(work: Path) -> None:
    """Write a gcov branch/line summary of first-party src/ code to COVERAGE_DIR."""
    out = Path(COVERAGE_DIR or ".")
    out.mkdir(parents=True, exist_ok=True)
    notes = sorted(work.glob("*src_*.gcno"))
    report = subprocess.run(  # noqa: S603
        ["gcov", "-b", "-c", "-n", *map(str, notes)],  # noqa: S607
        cwd=work, check=True, text=True, capture_output=True,
    )  # fmt: skip
    (out / "gcov.txt").write_text(report.stdout)
    print(report.stdout)
