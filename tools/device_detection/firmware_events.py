"""Parse the structured UART events shared by the chat and stress tools."""

import re
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from functools import cache
from pathlib import Path

from tools.device_detection.evidence import DeviceRole

MODEL_HEADER = Path(__file__).resolve().parents[2] / "src/shared/fota/model.h"
_ACTION_BLOCK = re.compile(r"enum class ActionKind[^{]*\{(?P<body>[^}]*)\}")
_ACTION_NAME = re.compile(r"\b(k[A-Za-z0-9]+)\b")
_SENSITIVE = re.compile(
    r"(?i)(?P<name>\b[\w.-]*(?:key|secret|token|passw(?:or)?d|hmac|usersig|userrow)[\w.-]*)"
    r"(?P<sep>[\"']?\s*[:=]\s*[\"']?)(?P<value>[^\s\"',}]+)"
)
_PUBLIC_SUFFIXES = ("_version", "_id", "_bytes", "_size", "_len", "_offset")
_FOTA_LINE = re.compile(r"\[(?P<tag>GATEWAY|RECEIVER)\] (?P<name>FOTA_[A-Z_]+)(?: (?P<arg>\S.*))?")
_ACTION_LINE = re.compile(r"\[(?P<tag>[SR])\] (?P<kind>[0-9A-F]{2}) (?P<ticket>[0-9A-F]{4})")
_SESSION = re.compile(r"[0-9A-F]{8}")
_BUILD = re.compile(r"[0-9A-Fa-f]{64}")
_POLL = re.compile(r"([0-9A-F]{8}) ([0-9A-F]{8}) ([0-9A-F]{4})")
_LINE = re.compile(r"\[(?P<role>[A-Z]+)\]\s+(?P<name>[A-Z_]+)(?:\s+(?P<fields>.*))?")
_FIELD = re.compile(r"(?:^|\s)([A-Z][A-Z0-9_]*)=(\S*)")


def _hide(match: re.Match[str]) -> str:
    if match["name"].lower().endswith(_PUBLIC_SUFFIXES):
        return match[0]
    return f"{match['name']}{match['sep']}<redacted>"


def redact(text: str) -> str:
    """Hide the value of key, secret, token, password and HMAC fields; keep public values."""
    return _SENSITIVE.sub(_hide, text)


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


class FotaName(StrEnum):
    """FOTA events the Sender and Receiver applications log."""

    START = "FOTA_START"
    SUCCESS = "FOTA_SUCCESS"
    FAILED = "FOTA_FAILED"
    INSTALL_REQUEST = "FOTA_INSTALL_REQUEST"
    READY = "FOTA_READY"
    BLOCKED = "FOTA_BLOCKED"
    BOOT = "FOTA_BOOT"
    ACTIVE = "FOTA_ACTIVE"
    INIT_FAILED = "FOTA_INIT_FAILED"
    GOLDEN_OK = "FOTA_GOLDEN_OK"
    GOLDEN_FAILED = "FOTA_GOLDEN_FAILED"
    METRICS = "FOTA_METRICS"
    ACTION = "ACTION"
    UNKNOWN_ACTION = "UNKNOWN_ACTION"
    MALFORMED = "FOTA_MALFORMED"


@dataclass(frozen=True, slots=True)
class FotaEvent:
    """A typed FOTA event; ``origin`` is the board the firmware tag names."""

    line: CapturedLine
    name: FotaName
    origin: DeviceRole
    session: int | None = None
    build_id: str | None = None
    action: str | None = None
    ticket: int | None = None
    values: tuple[int, ...] = ()


def _origin(tag: str) -> DeviceRole:
    return DeviceRole.GATEWAY if tag in {"GATEWAY", "S"} else DeviceRole.TRACKER


@dataclass(frozen=True, slots=True)
class _Fields:
    session: int | None = None
    build_id: str | None = None
    values: tuple[int, ...] = ()


def _none(arg: str | None) -> _Fields | None:
    return _Fields() if arg is None else None


def _session(arg: str | None) -> _Fields | None:
    return _Fields(session=int(arg, 16)) if arg and _SESSION.fullmatch(arg) else None


def _optional_session(arg: str | None) -> _Fields | None:
    return _Fields() if arg is None else _session(arg)


def _build(arg: str | None) -> _Fields | None:
    return _Fields(build_id=arg) if arg and _BUILD.fullmatch(arg) else None


def _poll(arg: str | None) -> _Fields | None:
    poll = _POLL.fullmatch(arg or "")
    return _Fields(values=tuple(int(part, 16) for part in poll.groups())) if poll else None


def _crc(arg: str | None) -> _Fields | None:
    return _Fields(values=(int(arg, 16),)) if arg and _SESSION.fullmatch(arg) else None


_PARSERS: dict[FotaName, Callable[[str | None], _Fields | None]] = {
    FotaName.START: _session,
    FotaName.SUCCESS: _session,
    FotaName.ACTIVE: _session,
    FotaName.FAILED: _optional_session,
    FotaName.READY: _build,
    FotaName.BOOT: _build,
    FotaName.METRICS: _poll,
    FotaName.GOLDEN_OK: _crc,
    FotaName.INSTALL_REQUEST: _none,
    FotaName.BLOCKED: _none,
    FotaName.INIT_FAILED: _none,
    FotaName.GOLDEN_FAILED: _none,
}


def _arguments(name: FotaName, arg: str | None) -> _Fields | None:
    parser = _PARSERS.get(name)
    return parser(arg) if parser else None


def _action_event(line: CapturedLine, match: re.Match[str]) -> FotaEvent:
    kinds = action_kinds()
    ordinal = int(match["kind"], 16)
    origin = _origin(match["tag"])
    if ordinal >= len(kinds):
        return FotaEvent(line, FotaName.UNKNOWN_ACTION, origin, values=(ordinal,))
    return FotaEvent(
        line, FotaName.ACTION, origin, action=kinds[ordinal], ticket=int(match["ticket"], 16)
    )


def _fota_event(line: CapturedLine, match: re.Match[str]) -> FotaEvent:
    origin = _origin(match["tag"])
    try:
        name = FotaName(match["name"])
    except ValueError:
        return FotaEvent(line, FotaName.MALFORMED, origin)
    fields = _arguments(name, match["arg"])
    if fields is None:
        return FotaEvent(line, FotaName.MALFORMED, origin)
    return FotaEvent(
        line, name, origin, session=fields.session, build_id=fields.build_id, values=fields.values
    )


def parse_fota(line: CapturedLine) -> FotaEvent | None:
    """Return the typed event of a stdout line; malformed FOTA lines are kept, not dropped."""
    if line.stream is not StreamKind.STDOUT:
        return None
    if action := _ACTION_LINE.fullmatch(line.text):
        return _action_event(line, action)
    if fota := _FOTA_LINE.fullmatch(line.text):
        return _fota_event(line, fota)
    return None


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
