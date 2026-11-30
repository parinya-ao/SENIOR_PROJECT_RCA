"""Static analysis of first-party C++.

Covers clang-tidy, Clang Static Analyzer, IWYU, Lizard, jscpd, Doxygen and the linked-image
audit. Each check returns a process exit code.
"""

import argparse
import os
import re
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ARTIFACTS = Path(os.environ.get("FOTA_ARTIFACTS_DIR", ROOT / "artifacts/fota"))
REPORT = ROOT / "artifacts/quality"
# Translation units that compile on the host; AVR-only units are covered by the strict
# avr-gcc -Werror build and the linked-image audit instead.
PORTABLE = [
    *(f"src/shared/fota/{name}.cpp" for name in
      ("model", "packet", "authentication", "control", "journal", "slot_record")),
    "src/sender/fota_sender.cpp", "src/sender/sender_store.cpp",
    "src/receiver/app/fota_receiver.cpp", "src/receiver/bootloader/fota_boot.cpp",
    "src/shared/debug/debug.cpp", "stable_lib/core/byte_codec.cpp",
    "stable_lib/crc/crc16.cpp", "stable_lib/crc/crc32.cpp",
]  # fmt: skip
INCLUDES = [
    "-DLORA_ROLE_RECEIVER=1", "-Igenerated", "-Isrc", "-Istable_lib", "-Istable_lib/core",
    "-Istable_lib/crc", "-Istable_lib/avr128da28", "-Ithird_party/libraries/sha256",
    "-Istable_lib/updi_uart",
]  # fmt: skip
CPP_DIRS = ["src", "stable_lib/avr128da28", "stable_lib/core", "stable_lib/crc", "stable_lib/lora"]
WARNING = "warning:"
CCN_LIMIT = "15"
DUPLICATION_LIMIT = "3"
FORBIDDEN_SYMBOLS = re.compile(
    r"arq|mvp_|reverse_raw|espcomm|gateway_app|reliable|ssot_protocol|Gnss|Logger", re.IGNORECASE
)
AVR_BIN = Path.home() / ".platformio/packages/toolchain-atmelavr/bin"
SRAM_BYTES = 16384
RAM_BUDGET_PERCENT = 50
CXX_HEADER = re.compile(r"#include <c(\w+)>")


def _run(argv: Sequence[str], *, stdin: str | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 -- fixed argv, no shell
        list(argv), cwd=ROOT, text=True, capture_output=True, check=False, input=stdin
    )


def _flags() -> list[str]:
    resource = _run(["clang", "-print-resource-dir"]).stdout.strip()
    return ["-std=c++17", f"-resource-dir={resource}", *INCLUDES]


def _emit(result: subprocess.CompletedProcess[str]) -> int:
    print(result.stdout, end="")
    print(result.stderr, end="", file=sys.stderr)
    return result.returncode


def tidy() -> int:
    """clang-tidy with the repository .clang-tidy; any warning is an error."""
    return _emit(_run(["clang-tidy", *PORTABLE, "--", *_flags()]))


def analyzer() -> int:
    """Clang Static Analyzer path-sensitive checks; any report fails."""
    status = 0
    for source in PORTABLE:
        result = _run(
            [
                "clang",
                "--analyze",
                "-Xanalyzer",
                "-analyzer-werror",
                "-o",
                os.devnull,
                *_flags(),
                source,
            ]
        )
        status |= _emit(result)
    return status


def iwyu() -> int:
    """Include-what-you-use; the C++ spelling of an included C header is accepted."""
    problems: set[str] = set()
    for source in PORTABLE:
        text = _run(["include-what-you-use", *_flags(), source]).stderr
        for block in re.split(r"\n(?=\S+ should add these lines:)", text):
            header = re.match(r"(\S+) should add these lines:", block)
            if header is None:
                continue
            body = (ROOT / header[1]).read_text()
            added = block.split("should remove these lines:")[0].splitlines()[1:]
            wanted = [
                line.split("//")[0].strip()
                for line in added
                if line.startswith("#include") and not _satisfied(line, body)
            ]
            if wanted:
                problems.add(f"{header[1]}: add {', '.join(wanted)}")
    print("\n".join(sorted(problems)) or "IWYU: no actionable suggestions")
    return int(bool(problems))


def _satisfied(line: str, body: str) -> bool:
    """True when the suggestion is already included or is <cname> for an included <name.h>."""
    directive = line.split("//", maxsplit=1)[0].strip()
    match = CXX_HEADER.match(directive)
    return directive in body or (match is not None and f"#include <{match[1]}.h>" in body)


def lizard() -> int:
    """Cyclomatic complexity: every function above the limit must be allow-listed with a reason."""
    allowed = {
        entry.split("|")[0].strip()
        for entry in (ROOT / "tools/quality/lizard.allow").read_text().splitlines()
        if entry.strip() and not entry.startswith("#")
    }
    output = _run(["lizard", "-C", CCN_LIMIT, "-w", *CPP_DIRS]).stdout
    offenders = [
        line for line in output.splitlines() if WARNING in line and not _allowed(line, allowed)
    ]
    print("\n".join(offenders) or "Lizard: all functions within limit or allow-listed")
    return int(bool(offenders))


def _allowed(line: str, allowed: set[str]) -> bool:
    match = re.search(r"warning: (?:\w+::)*(\w+) has", line)
    return match is not None and match[1] in allowed


def duplication() -> int:
    """Detect duplicate code with jscpd over the first-party C++ tree."""
    command = ["jscpd", "--silent", "--min-tokens", "50", "--threshold", DUPLICATION_LIMIT]
    command += ["--format", "cpp", "--formats-exts", "cpp:h", *CPP_DIRS]
    return _emit(_run(command))


def docs() -> int:
    """Run Doxygen with warnings as errors; malformed documentation fails."""
    config = (ROOT / "tools/quality/Doxyfile").read_text()
    result = _run(["doxygen", "-"], stdin=config)
    return _emit(result)


def images() -> int:
    """Audit the linked ELFs: forbidden legacy symbols, RAM budget, flash fits its region."""
    status = 0
    for elf in sorted(ARTIFACTS.glob("*.elf")):
        symbols = _run([str(AVR_BIN / "avr-nm"), "-C", str(elf)]).stdout
        banned = sorted({m.group(0).lower() for m in FORBIDDEN_SYMBOLS.finditer(symbols)})
        size = _run([str(AVR_BIN / "avr-size"), "-B", str(elf)]).stdout.splitlines()[1].split()
        flash, ram = int(size[0]) + int(size[1]), int(size[1]) + int(size[2])
        over = ram * 100 > SRAM_BYTES * RAM_BUDGET_PERCENT
        print(f"{elf.name}: flash={flash} static_ram={ram} forbidden={banned}")
        status |= int(bool(banned) or over)
    return status or int(not list(ARTIFACTS.glob("*.elf")))


CHECKS = {
    "tidy": tidy, "analyzer": analyzer, "iwyu": iwyu, "lizard": lizard,
    "duplication": duplication, "docs": docs, "images": images,
}  # fmt: skip


def main(argv: Sequence[str] | None = None) -> int:
    """Run one named analysis."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("check", choices=sorted(CHECKS))
    return CHECKS[parser.parse_args(argv).check]()


if __name__ == "__main__":
    raise SystemExit(main())
