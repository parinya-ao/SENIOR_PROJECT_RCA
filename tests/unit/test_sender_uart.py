"""UART exchanges through the real subprocess capture adapter."""

import sys
from pathlib import Path

import pytest

from tools.adapters import sender_uart
from tools.adapters.sender_uart import GatewayUart
from tools.contract.loader import load_contract
from tools.firmware.domain import FirmwareFormat, FirmwareImage, FirmwareMetadata, ValidatedFirmware
from tools.firmware.service import validate_receiver
from tools.quality.host_tests import build_e2e
from tools.sender_transfer import transfer

SERIAL = "0102030405060708090a0b0c0d0e0f10"
HELLO = """
import sys
command, run = sys.stdin.readline().split()
assert command == "@H"
print("[GATEWAY] UART1 00000000 READY " + sys.argv[1] + " READY", flush=True)
print("[GATEWAY] UART1 " + run + " READY " + sys.argv[1] + " READY", flush=True)
"""


def test_handshake_uses_fresh_run_and_enrolled_identity(tmp_path: Path) -> None:
    """Ignore a stale ready line and verify the responding device."""
    gateway = tmp_path / "fake_gateway.py"
    gateway.write_text(HELLO)
    with GatewayUart("fake", lambda *_: [sys.executable, str(gateway), SERIAL]) as uart:
        assert uart.handshake(bytes.fromhex(SERIAL)) == "READY"


def test_bounded_chunk_exchange(tmp_path: Path) -> None:
    """Serve the bytes requested by the fresh Gateway and ignore stale results."""
    image = tmp_path / "small.hex"
    image.write_text(":0260000001029B\n:00000001FF\n")
    firmware = validate_receiver(
        image, FirmwareMetadata(7, FirmwareFormat.HEX, "AVR128DA28"), load_contract(Path.cwd())
    )
    gateway = tmp_path / "fake_gateway.py"
    gateway.write_text(
        HELLO
        + """
command, run, size, version, crc = sys.stdin.readline().split()
assert command == "@S"
print(f"[GATEWAY] UART1 {run} GET 00000001 00000000 00000002", flush=True)
assert sys.stdin.readline().split() == ["@D", run, "00000001", crc, "0102"]
print(f"[GATEWAY] UART1 00000000 VERIFIED 00000001 {size} {version} {crc}", flush=True)
print(f"[GATEWAY] UART1 {run} START 00000001", flush=True)
print(f"[GATEWAY] UART1 {run} PAGE 00000002 00000000 00000078", flush=True)
print(f"[GATEWAY] UART1 {run} STAGE wait-result 00000001", flush=True)
print(f"[GATEWAY] UART1 {run} VERIFIED 00000001 {size} {version} {crc}", flush=True)
"""
    )
    output: list[str] = []
    with GatewayUart("fake", lambda *_: [sys.executable, str(gateway), SERIAL]) as uart:
        uart.handshake(bytes.fromhex(SERIAL))
        assert transfer(uart, firmware, 128, output.append)
    assert any("durable_bytes=2" in line for line in output)
    assert output[-1] == "installation verified session=00000001"


@pytest.mark.parametrize(
    ("response", "reason"),
    [
        (
            'print(f"[GATEWAY] UART1 {run} GET 00000001 00000001 00000002", flush=True)',
            "image range",
        ),
        ('print(f"[GATEWAY] UART1 {run} GET 00000002 00000000 00000002", flush=True)', "sequence"),
        (
            'print(f"[GATEWAY] UART1 {run} GET 00000001 0000000Z 00000002", flush=True)',
            "hexadecimal",
        ),
        ("sys.exit(0)", "disconnected"),
        ("sys.stdin.readline()", "timed out"),
    ],
)
def test_bad_exchange_stops(tmp_path: Path, response: str, reason: str) -> None:
    """A corrupt or missing request fails with the last observed exchange stage."""
    gateway = tmp_path / "fake_gateway.py"
    gateway.write_text(HELLO + "command, run, *_ = sys.stdin.readline().split()\n" + response)
    image = FirmwareImage(0x6000, b"\x01\x02", load_contract(Path.cwd()).geometry)
    firmware = ValidatedFirmware(image, FirmwareMetadata(7, FirmwareFormat.HEX, "AVR128DA28"))
    output: list[str] = []
    with GatewayUart(
        "fake", lambda *_: [sys.executable, str(gateway), SERIAL], timeout=0.3
    ) as uart:
        uart.handshake(bytes.fromhex(SERIAL))
        assert not transfer(uart, firmware, 128, output.append)
    failure = next(line for line in output if line.startswith("Gateway exchange failed"))
    assert reason in failure
    assert "last_confirmed=gateway-ready" in failure


def test_handshake_rejects_wrong_adapter_identity(tmp_path: Path) -> None:
    """Even a fresh reply cannot authorize using a different AVR."""
    gateway = tmp_path / "fake_gateway.py"
    gateway.write_text(HELLO)
    with (
        GatewayUart("fake", lambda *_: [sys.executable, str(gateway), SERIAL]) as uart,
        pytest.raises(PermissionError, match="differs from enrollment"),
    ):
        uart.handshake(bytes(16))


def test_native_gateway_checks_chunk_crc_and_sequence_then_reports_history(tmp_path: Path) -> None:
    """The native Gateway rejects corrupt chunks before sealing and reuses the saved result."""
    image = FirmwareImage(0x6000, b"\x01\x02", load_contract(Path.cwd()).geometry)
    firmware = ValidatedFirmware(image, FirmwareMetadata(7, FirmwareFormat.HEX, "AVR128DA28"))
    binary = build_e2e(tmp_path)
    expected = tmp_path / "expected.bin"
    expected.write_bytes(image.payload)
    argv = [str(binary), "--uart", str(expected), "7", "none"]
    output: list[str] = []
    with GatewayUart("fake", lambda *_: argv) as uart:
        assert uart.handshake(bytes.fromhex(SERIAL)) == "READY"
        crc = f"{image.crc32:08X}"
        uart.write("S", "00000002", "00000007", crc)
        assert uart.read() == ["GET", "00000001", "00000000", "00000002"]
        uart.write("D", "00000001", crc, "0000")
        uart.write("D", "00000002", "41D912FF", "0000")
        uart.write("D", "00000001", crc, "0102")
        while (frame := uart.read())[0] != "VERIFIED":
            assert frame[0] != "ERROR", frame
            if frame[0] == "GET":
                uart.write("D", frame[1], crc, "0102")
        assert frame[1:] == ["00000001", "00000002", "00000007", crc]
        assert uart.handshake(bytes.fromhex(SERIAL)) == "READY"
        mismatch = ValidatedFirmware(image, FirmwareMetadata(8, FirmwareFormat.HEX, "AVR128DA28"))
        assert not transfer(uart, mismatch, 128, output.append, recover=True)
        assert "no-matching-install" in output[-1]
        assert uart.handshake(bytes.fromhex(SERIAL)) == "READY"
        assert transfer(uart, firmware, 128, output.append, recover=True)
    assert output[-1] == "historical verified result session=00000001"


def test_gateway_terminal_requests_the_sram_mailbox() -> None:
    """The streaming session asks upditerm for block transfers before the port argument."""
    argv = sender_uart.mailbox_launcher("/dev/ttyUSB9", False)
    assert argv.index("-b") < argv.index("/dev/ttyUSB9")
    assert "-r" not in argv
