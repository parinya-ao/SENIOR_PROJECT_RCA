"""The Sender prints each frame the Gateway really reported, as it happens."""

import re
from typing import Self, cast

import pytest

from tools import sender
from tools.adapters.sender_uart import GatewayUart
from tools.core.geometry import FlashGeometry
from tools.device_detection.hardware_registry import EnrolledDevice
from tools.firmware.domain import (
    FirmwareFormat,
    FirmwareImage,
    FirmwareMetadata,
    ValidatedFirmware,
)
from tools.sender_transfer import NOTE, transfer

CHUNK = 128
SESSION = "00000003"
GEOMETRY = FlashGeometry(flash_bytes=131072, page_bytes=512, erased_byte=0xFF)
# 700 bytes: two 512-byte pages and six 128-byte chunks.
FIRMWARE = ValidatedFirmware(
    FirmwareImage(0x6000, bytes(700), GEOMETRY),
    FirmwareMetadata(2, FirmwareFormat.HEX, "avr128da28"),
)
SIZE, VERSION, CRC = f"{700:08X}", f"{2:08X}", f"{FIRMWARE.image.crc32:08X}"

GOOD_RUN = [
    ["HEARTBEAT"],
    ["GET", "00000001", "00000000", "00000080"],
    ["STAGE", "starting"],
    ["START", SESSION],
    ["GET", "00000002", "00000200", "00000080"],
    ["PAGE", "00000200", "00000001", "0000003C"],
    ["PAGE", "000002BC", "00000003", "0000003D"],
    ["STAGE", "wait-result", SESSION],
    ["VERIFIED", SESSION, SIZE, VERSION, CRC],
]


class ScriptedUart:
    """Plays back Gateway frames and records what the host wrote."""

    def __init__(self, frames: list[list[str]]) -> None:
        """Queue the frames the Gateway will report."""
        self.frames = list(frames)
        self.sent: list[tuple[str, ...]] = []

    def __enter__(self) -> Self:
        """Enter the fake connection."""
        return self

    def __exit__(self, *_: object) -> None:
        """Leave the fake connection."""

    def handshake(self, _serial: bytes) -> str:
        """Report a ready Gateway."""
        return "READY"

    def write(self, command: str, *fields: str) -> None:
        """Record a host frame."""
        self.sent.append((command, *fields))

    def read(self) -> list[str]:
        """Return the next Gateway frame."""
        return self.frames.pop(0)


class StubGateway:
    """Only the enrolled serial number is read."""

    serial_number = bytes(16)


def _lines(frames: list[list[str]]) -> list[str]:
    lines: list[str] = []
    transfer(cast(GatewayUart, ScriptedUart(frames)), FIRMWARE, CHUNK, lines.append)
    return lines


def test_every_gateway_frame_is_traced_with_direction_and_session() -> None:
    """RX and TX lines carry a host timestamp, the frame type and the known session."""
    traced = [line for line in _lines(GOOD_RUN) if re.match(r"t=\d+\.\d{3} (RX|TX) ", line)]
    assert [line.split()[2] for line in traced if " TX D " not in line] == [
        *["S", "HEARTBEAT", "GET", "STAGE", "START", "GET"],
        *["PAGE", "PAGE", "STAGE", "VERIFIED"],
    ]
    assert any(" TX S session=- size=700 version=2 " in line for line in traced)
    assert any(f" RX START session={SESSION}" in line for line in traced)
    assert any(f" RX VERIFIED session={SESSION} " in line for line in traced)


def test_get_reports_the_chunk_and_page_it_asked_for() -> None:
    """A chunk request names its place in the image and the stage the host is in."""
    lines = _lines(GOOD_RUN)
    gets = [line for line in lines if " RX GET " in line]
    first = "session=- stage=gateway-ready seq=00000001 chunk=1/6 page=1/2 offset=0 len=128"
    assert first in gets[0]
    assert f"session={SESSION} stage=start-accepted" in gets[1]
    assert "chunk=5/6 page=2/2 offset=512 len=128" in gets[1]
    assert any(" TX D session=- seq=00000001 len=128" in line for line in lines)


def test_page_frames_show_pages_retries_and_ack_latency_as_reported() -> None:
    """Page progress, retry change and ACK latency come only from the PAGE frame."""
    pages = [line for line in _lines(GOOD_RUN) if " RX PAGE " in line]
    assert "page=1/2 durable=512 retries=1 retry_delta=1 ack_ms=60" in pages[0]
    assert "page=2/2 durable=700 retries=3 retry_delta=2 ack_ms=61" in pages[1]


def test_the_trace_states_what_the_gateway_does_not_report() -> None:
    """No per-fragment LoRa ACK, NACK or timeout line is ever invented."""
    lines = _lines(GOOD_RUN)
    assert any("not reported" in line and "NACK" in line for line in lines)
    assert not any(re.search(r"\b(NACK|TIMEOUT)\b", line) for line in lines if " RX " in line)


def test_a_gateway_error_is_traced_before_the_failure_summary() -> None:
    """The raw ERROR frame is visible, then the existing decoded line."""
    lines = _lines([["START", SESSION], ["ERROR", "page", "retries-exhausted", "00000039"]])
    raw = next(i for i, line in enumerate(lines) if " RX ERROR " in line)
    assert "page retries-exhausted 00000039" in lines[raw]
    assert lines[raw + 1].startswith("Gateway error: page retries-exhausted retries=57")


def test_physical_transfer_reports_through_the_callers_flushing_emit(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Progress must reach the caller's emit, not a bare print that stdout may buffer."""
    uart = ScriptedUart(GOOD_RUN)
    monkeypatch.setattr(sender, "_gateway_port", lambda: "/dev/null")
    monkeypatch.setattr(sender, "GatewayUart", lambda _port: uart)
    lines: list[str] = []
    gateway = cast(EnrolledDevice, StubGateway())
    assert sender._physical(gateway, FIRMWARE, CHUNK, lines.append)
    assert any("durable_bytes=512 retries=1" in line for line in lines)
    assert any("Gateway UART identity and adapter verified" in line for line in lines)
    assert capsys.readouterr().out == ""


def test_get_trace_reports_fragment_and_uart_link() -> None:
    """A chunk request names its fragment inside the page and the UART link it used."""
    gets = [line for line in _lines(GOOD_RUN) if " RX GET " in line]
    assert "offset=512 len=128 fragment=1/4 link=uart" in gets[1]


def test_page_reports_percent_pages_and_eta() -> None:
    """Progress numbers derive from the durable bytes the Gateway reported."""
    reports = [line for line in _lines(GOOD_RUN) if line.startswith("durable_bytes=")]
    assert "durable_bytes=512 retries=1 ack_ms=60" in reports[0]
    assert "pages=1/2 percent=73.1" in reports[0]
    assert re.search(r"eta_s=\d+$", reports[0])


def test_links_are_tagged_by_what_was_observed() -> None:
    """UART frames, Gateway-reported LoRa outcomes and Gateway errors are never mixed."""
    lines = _lines([*GOOD_RUN[:4], ["ERROR", "page", "retries-exhausted", "00000039"]])
    by_kind = {line.split()[2]: line for line in lines if re.match(r"t=\d", line)}
    assert by_kind["S"].endswith("link=uart")
    assert by_kind["GET"].endswith("link=uart")
    assert by_kind["START"].endswith("link=lora")
    assert by_kind["STAGE"].endswith("link=lora")
    assert by_kind["ERROR"].endswith("link=gateway")
    assert any(" TX D " in line and line.endswith("link=uart") for line in lines)


def test_note_names_observability_gaps() -> None:
    """The one NOTE says what telemetry does not exist."""
    assert "Receiver and Bootloader FSM state are not reported" in NOTE
    assert "INSTALL transmission instant" in NOTE
    assert "retry reason" in NOTE
