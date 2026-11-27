"""Compile the portable module contracts independently of Arduino."""

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class CppInterfaceTests(unittest.TestCase):
    def test_role_log_payload_limit_and_directional_metadata(self) -> None:
        """Keep payload evidence bounded, exact, and correlated by role/campaign."""
        with tempfile.TemporaryDirectory() as directory:
            binary = str(Path(directory) / "role-log")
            result = subprocess.run(
                [
                    "g++",
                    "-std=c++17",
                    "-Wall",
                    "-Wextra",
                    "-Werror",
                    "-Istable_lib/updi_uart",
                    "-Isrc",
                    "tests/role_log_test.cpp",
                    "-o",
                    binary,
                ],
                cwd=ROOT,
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            completed = subprocess.run(
                [binary], capture_output=True, text=True, timeout=10, check=False
            )
            self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)

    def test_sd_line_reader_truncates_overlong_lines_without_losing_sync(self) -> None:
        """Recover after an overlong SD line without losing the next command."""
        with tempfile.TemporaryDirectory() as directory:
            binary = str(Path(directory) / "sd_utils")
            result = subprocess.run(
                [
                    "clang",
                    "--driver-mode=g++",
                    "-std=c++17",
                    "-fsanitize=address,undefined",
                    "-Itests/sd_stub",
                    "-Itests/mvp_stub",
                    "-Istable_lib/storage",
                    "-Istable_lib/logger",
                    "-Istable_lib/debug",
                    "-Istable_lib/printf",
                    "tests/sd_utils_test.cpp",
                    "stable_lib/storage/sd-utils.cpp",
                    "stable_lib/storage/raw-storage.cpp",
                    "stable_lib/logger/logger.cpp",
                    "-o",
                    binary,
                ],
                cwd=ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            subprocess.run([binary], check=True)

    def test_command_grammar_and_overflow_recovery(self) -> None:
        """Reject malformed commands and resume after the bounded input buffer."""
        with tempfile.TemporaryDirectory() as directory:
            for role in ("SENDER", "RECEIVER"):
                binary = str(Path(directory) / role)
                result = subprocess.run(
                    [
                        "g++",
                        "-std=c++17",
                        "-Wall",
                        "-Wextra",
                        "-Werror",
                        "-Iinclude",
                        "-Isrc/shared/arq",
                        "-DARQ_TEST_MODE=1",
                        "-DLORA_ROLE_" + role,
                        "tests/arq/commands_test.cpp",
                        "src/shared/arq/commands.cpp",
                        "-o",
                        binary,
                    ],
                    cwd=ROOT,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(result.returncode, 0, result.stderr)
                subprocess.run([binary], check=True)

    def test_diagnostics_queue_is_bounded_and_nonblocking(self) -> None:
        """Preserve bounded diagnostic queuing without blocking the caller."""
        with tempfile.TemporaryDirectory() as directory:
            binary = str(Path(directory) / "diagnostics")
            result = subprocess.run(
                [
                    "clang",
                    "--driver-mode=g++",
                    "-std=c++17",
                    "-fsanitize=address,undefined",
                    "-Itests/arq/stub",
                    "-Itests/raw_mvp_stub",
                    "-Iinclude",
                    "tests/arq/diagnostics_test.cpp",
                    "-o",
                    binary,
                ],
                cwd=ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            subprocess.run([binary], check=True)

    def test_headers_are_self_contained(self) -> None:
        """Compile the protocol headers and the standalone LoRa interface."""
        headers = [
            "arq_codec.h",
            "arq_sender.h",
            "arq_receiver.h",
            "ssot_codec.h",
            "ssot_session.h",
            "ssot_control_input.h",
            "lora.h",
        ]
        for header in headers:
            with self.subTest(header=header):
                include_paths = (
                    ["-Itests/radio_stub", "-Istable_lib/lora"]
                    if header == "lora.h"
                    else [
                        "-Isrc/shared/arq",
                        "-Isrc/shared/radio_protocol",
                        "-Istable_lib/lora",
                        "-Iinclude",
                    ]
                )
                result = subprocess.run(  # noqa: S603 -- compiler and include paths are fixed
                    [
                        "g++",
                        "-std=c++17",
                        "-Wall",
                        "-Wextra",
                        "-Werror",
                        "-fsyntax-only",
                        *include_paths,
                        "-x",
                        "c++",
                        "-",
                    ],
                    cwd=ROOT,
                    input=f"#include <{header}>\n",
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_named_states_remain_distinct_from_wire_bytes(self) -> None:
        """Keep internal enum states from implicitly changing wire values."""
        result = subprocess.run(
            [
                "g++",
                "-std=c++17",
                "-fsyntax-only",
                "-Isrc/shared/arq",
                "-Isrc/shared/radio_protocol",
                "-Istable_lib/lora",
                "-Iinclude",
                "-x",
                "c++",
                "-",
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=False,
            input="""#include "arq_sender.h"
#include "ssot_session.h"
static_assert(sizeof(arq::SenderState) == sizeof(int));
static_assert(sizeof(ssot::CampaignState) == sizeof(int));
arq::Sender sender{};
ssot::Campaign campaign{};
""",
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def _compile_and_run(self, *sources_and_flags: str) -> None:
        """Compile the actual library sources and run their assertions."""
        compiler = shutil.which("g++")
        self.assertIsNotNone(compiler, "a native g++ compiler is required")
        assert compiler is not None
        with tempfile.TemporaryDirectory() as directory:
            binary = Path(directory) / "native"
            result = subprocess.run(
                [compiler, "-std=c++17", *sources_and_flags, "-o", str(binary)],
                cwd=ROOT,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            subprocess.run([binary], cwd=directory, check=True)

    def test_checksum_vectors_and_nvm_page_flow(self) -> None:
        """Exercise streaming CRC, SHA-256, HMAC and NVM boundaries."""
        self._compile_and_run(
            "-Iinclude",
            "-Istable_lib/avr128da28",
            "-Istable_lib/core",
            "-Istable_lib/crc",
            "-Istable_lib/sha256",
            "tests/low_level_test.cpp",
            "stable_lib/crc/crc16.cpp",
            "stable_lib/crc/crc32.cpp",
            "stable_lib/sha256/Crypto.cpp",
            "stable_lib/sha256/Hash.cpp",
            "stable_lib/sha256/SHA256.cpp",
        )

    def test_disk_adapter_timeout_and_write_completion(self) -> None:
        """Exercise donor SPI reply, busy timeout, and error fixtures on target code."""
        self._compile_and_run(
            "-DF_CPU=20000000UL",
            "-Itests/fatfs_stub",
            "-Istable_lib/fatfs",
            "tests/fatfs_disk_test.cpp",
        )
