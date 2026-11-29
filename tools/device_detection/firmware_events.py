"""Parse the structured UART events shared by the chat and stress tools."""

import re
from dataclasses import dataclass
from enum import StrEnum
from functools import cache
from pathlib import Path

from tools.device_detection.evidence import DeviceRole

MODEL_HEADER = Path(__file__).resolve().parents[2] / "src/shared/fota/model.h"
_ACTION_BLOCK = re.compile(r"enum class ActionKind[^{]*\{(?P<body>[^}]*)\}")
_ACTION_NAME = re.compile(r"\b(k[A-Za-z0-9]+)\b")
_LINE = re.compile(r"\[(?P<role>[A-Z]+)\]\s+(?P<name>[A-Z_]+)(?:\s+(?P<fields>.*))?")
_FIELD = re.compile(r"(?:^|\s)([A-Z][A-Z0-9_]*)=(\S*)")


class FirmwareEventName(StrEnum):
    """Events emitted by the addressed LoRa diagnostic firmware."""

    ACK_ACCEPTED = "ACK_ACCEPTED"
    ACK_CONFIRM_RETRY = "ACK_CONFIRM_RETRY"
    ACK_CONFIRM_RX = "ACK_CONFIRM_RX"
    ACK_CONFIRM_TIMEOUT = "ACK_CONFIRM_TIMEOUT"
    ACK_CONFIRM_TX_DONE = "ACK_CONFIRM_TX_DONE"
    ACK_REJECTED = "ACK_REJECTED"
    ACK_SUPPRESSED = "ACK_SUPPRESSED"
    ACK_TIMEOUT = "ACK_TIMEOUT"
    ACK_TX_DONE = "ACK_TX_DONE"
    CRC_ERROR = "CRC_ERROR"
    DATA_ADDRESS = "DATA_ADDRESS"
    DATA_REJECTED = "DATA_REJECTED"
    DATA_TX_BEGIN = "DATA_TX_BEGIN"
    DATA_TX_DONE = "DATA_TX_DONE"
    DATA_VALIDATED = "DATA_VALIDATED"
    DUPLICATE_IGNORED = "DUPLICATE_IGNORED"
    ECHO_SUPPRESSED_TEST = "ECHO_SUPPRESSED_TEST"
    ECHO_TIMEOUT = "ECHO_TIMEOUT"
    INTERACTIVE_CAPS = "INTERACTIVE_CAPS"
    INTERACTIVE_READY = "INTERACTIVE_READY"
    NACK_RX = "NACK_RX"
    NACK_TX_DONE = "NACK_TX_DONE"
    PARKED = "PARKED"
    PARKED_E0 = "PARKED_E0"
    PAYLOAD_BYTES = "PAYLOAD_BYTES"
    PORT_RELEASED = "PORT_RELEASED"
    RESET = "RESET"
    RETRY_SCHEDULED = "RETRY_SCHEDULED"
    ROUND_TRIP_DONE = "ROUND_TRIP_DONE"
    RX_READY = "RX_READY"
    TIMEOUT = "TIMEOUT"
    TX_TIMEOUT = "TX_TIMEOUT"


@dataclass(frozen=True, slots=True)
class ParsedFirmwareEvent:
    """Recognized event label, device role, fields, and verbatim UART line."""

    role: DeviceRole
    name: FirmwareEventName
    fields: dict[str, str]
    raw: str


class StreamKind(StrEnum):
    """Where a captured line came from."""

    STDOUT = "stdout"
    STDERR = "stderr"
    HOST = "host"
    LIFECYCLE = "lifecycle"


@dataclass(frozen=True, slots=True)
class CapturedLine:
    """One framed line with the connection that produced it and its host arrival time."""

    role: DeviceRole
    generation: int
    sequence: int
    received_ns: int
    stream: StreamKind
    text: str
    truncated: bool = False
    partial: bool = False
    decode_errors: int = 0


def frame_lines(buffer: bytes, chunk: bytes, limit: int) -> tuple[list[tuple[bytes, bool]], bytes]:
    """Split buffered bytes into lines of at most ``limit`` bytes; keep a bounded remainder."""
    *complete, rest = (buffer + chunk).split(b"\n")
    lines = []
    for raw in complete:
        line = raw.removesuffix(b"\r")
        lines.append((line[:limit], len(line) > limit))
    return lines, rest[: limit + 2]


@cache
def action_kinds() -> tuple[str, ...]:
    """Return the firmware action names in ordinal order, read from the C++ enum."""
    block = _ACTION_BLOCK.search(MODEL_HEADER.read_text(encoding="ascii"))
    if block is None:
        msg = "ActionKind enum not found in the firmware model header"
        raise ValueError(msg)
    return tuple(_ACTION_NAME.findall(block["body"]))


def parse_firmware_event_line(line: str) -> ParsedFirmwareEvent | None:
    """Ignore unrelated lines and reject ambiguous fields on recognized events."""
    match = _LINE.fullmatch(line.strip())
    if match is None or (role := DeviceRole.from_legacy(match["role"])) is None:
        return None
    try:
        name = FirmwareEventName(match["name"])
    except ValueError:
        return None
    pairs = _FIELD.findall(match["fields"] or "")
    fields = dict(pairs)
    if len(fields) != len(pairs):
        msg = "duplicate firmware event field"
        raise ValueError(msg)
    return ParsedFirmwareEvent(role, name, fields, line)
