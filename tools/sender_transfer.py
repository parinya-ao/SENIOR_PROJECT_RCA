"""Serve the immutable image and report evidence from one Gateway UART run."""

import binascii
import contextlib
import re
import time
from collections.abc import Callable
from dataclasses import dataclass

from tools.adapters.sender_uart import GatewayUart
from tools.firmware.domain import FirmwareImage, ValidatedFirmware

RUN_SECONDS = 4 * 60 * 60
GATEWAY_READY = "gateway-ready"
ERROR_KIND = "ERROR"
WAIT_RESULT = "wait-result"
_HEX_WORD = re.compile(r"[0-9A-F]{8}")


@dataclass
class _Progress:
    stage: str = GATEWAY_READY
    session: str = ""
    durable: int = 0
    request: tuple[int, int, int] = (0, 0, 0)


def _hex_fields(fields: list[str]) -> tuple[int, ...]:
    if any(not _HEX_WORD.fullmatch(field) for field in fields):
        msg = "invalid Gateway hexadecimal field"
        raise ValueError(msg)
    return tuple(int(field, 16) for field in fields)


NOTE = (
    "Gateway reports START, PAGE (durable bytes, cumulative retries, ack_ms), STAGE and the "
    "final result; per-fragment LoRa ACK, NACK and timeout are not reported. GET is the "
    "Gateway's UART read of one chunk, not proof that the chunk was transmitted. Receiver and "
    "Bootloader FSM state are not reported; the INSTALL transmission instant is not reported "
    "(STAGE wait-result means it was sent); retry reason is not reported, only cumulative retries."
)
UART_KINDS = frozenset({"S", "R", "D", "GET", "HEARTBEAT"})


@dataclass
class _Trace:
    """One flushed line per frame the host exchanges with the Gateway; observed values only."""

    emit: Callable[[str], None]
    started: float
    image: FirmwareImage
    chunk: int
    retries: int = 0

    def line(self, direction: str, kind: str, session: str, detail: str = "") -> None:
        elapsed = time.monotonic() - self.started
        link = "uart" if kind in UART_KINDS else "gateway" if kind == ERROR_KIND else "lora"
        body = f"t={elapsed:.3f} {direction} {kind} session={session or '-'} {detail}".rstrip()
        self.emit(f"{body} link={link}")

    def frame(self, frame: list[str], p: _Progress) -> None:
        """Trace a Gateway frame before it is acted on, so a rejected frame is still visible."""
        kind, *fields = frame
        detail, session = " ".join(fields), p.session
        with contextlib.suppress(ValueError):  # the handler rejects a malformed frame
            match kind:
                case "GET":
                    detail = self._get(fields, p)
                case "PAGE":
                    detail = self._page(fields)
                case "START" if fields:
                    session = fields[0]
        self.line("RX", kind, session, detail)

    def _get(self, fields: list[str], p: _Progress) -> str:
        _, offset, length = _hex_fields(fields)
        chunks = -(-self.image.size // self.chunk)
        return (
            f"stage={p.stage} seq={fields[0]} chunk={offset // self.chunk + 1}/{chunks} "
            f"page={offset // self.image.geometry.page_bytes + 1}/{self.image.page_count} "
            f"offset={offset} len={length} "
            f"fragment={offset % self.image.geometry.page_bytes // self.chunk + 1}/"
            f"{self.image.geometry.page_bytes // self.chunk}"
        )

    def _page(self, fields: list[str]) -> str:
        durable, retries, latency = _hex_fields(fields)
        delta, self.retries = retries - self.retries, retries
        pages = -(-durable // self.image.geometry.page_bytes)
        return (
            f"page={pages}/{self.image.page_count} durable={durable} retries={retries} "
            f"retry_delta={delta} ack_ms={latency}"
        )


def _serve(uart: GatewayUart, trace: _Trace, p: _Progress, fields: list[str]) -> None:
    seq, offset, length = _hex_fields(fields)
    request = (seq, offset, length)
    image = trace.image
    if (
        (request != p.request and seq != p.request[0] + 1)
        or not 0 < length <= trace.chunk
        or offset + length > image.size
    ):
        msg = "Gateway requested an invalid sequence or image range"
        raise ValueError(msg)
    if p.stage == GATEWAY_READY:
        p.stage = "sealing"
    p.request = request
    data = image.payload[offset : offset + length]
    uart.write("D", f"{seq:08X}", f"{binascii.crc32(data):08X}", data.hex().upper())
    trace.line("TX", "D", p.session, f"seq={seq:08X} len={length}")


def _page(
    fields: list[str],
    p: _Progress,
    emit: Callable[[str], None],
    started: float,
    image: FirmwareImage,
) -> None:
    size = image.size
    durable, retries, latency = _hex_fields(fields)
    if not p.session or not 0 < durable <= size or durable < p.durable:
        msg = "invalid durable progress from Gateway"
        raise ValueError(msg)
    if durable > p.durable:
        p.durable = durable
        p.stage = "page-acknowledged"
        rate = durable / max(time.monotonic() - started, 0.001)
        pages = -(-durable // image.geometry.page_bytes)
        emit(
            f"durable_bytes={durable} retries={retries} ack_ms={latency} throughput_Bps={rate:.1f} "
            f"pages={pages}/{image.page_count} percent={durable * 100 / size:.1f} "
            f"eta_s={(size - durable) / rate:.0f}"
        )


def _stage(frame: list[str], p: _Progress, emit: Callable[[str], None]) -> None:
    match frame:
        case ["START", session]:
            (number,) = _hex_fields([session])
            if p.session or not number:
                msg = "unexpected LoRa START acceptance"
                raise ValueError(msg)
            p.session = session
            p.stage = "start-accepted"
            emit(f"START accepted (provisional) session={session}")
        case ["STAGE", "starting"]:
            p.stage = "starting"
            emit("LoRa START exchange")
        case ["STAGE", "wait-result", session]:
            (number,) = _hex_fields([session])
            if not number or (p.session and p.session != session):
                msg = "Gateway reported a different install session"
                raise ValueError(msg)
            p.stage, p.session = WAIT_RESULT, session
            emit(f"INSTALL pending session={session}")
        case ["HEARTBEAT"]:
            pass
        case _:
            msg = "unexpected Gateway UART frame"
            raise ValueError(msg)


def _terminal(
    fields: list[str], expected: tuple[str, ...], p: _Progress, *, historical: bool
) -> str:
    session, *_ = _hex_fields(fields)
    if (
        tuple(fields[1:]) != expected
        or not session
        or (not historical and (p.stage != WAIT_RESULT or fields[0] != p.session))
    ):
        msg = "Gateway result does not match the requested install"
        raise ValueError(msg)
    return fields[0]


def _failed(frame: list[str], p: _Progress, emit: Callable[[str], None]) -> None:
    match frame:
        case ["REMOTE", phase, code]:
            (reason,) = _hex_fields([code])
            source = "historical" if phase == "historical" else "receiver"  # noqa: PLR2004
            emit(
                f"Gateway error: {phase} {source}-authenticated-error {reason} "
                f"last_confirmed={p.stage}"
            )
        case ["ERROR", stage, reason, *metrics]:
            (retries,) = _hex_fields(metrics) if metrics else (None,)
            retry_detail = f" retries={retries}" if retries is not None else ""
            emit(f"Gateway error: {stage} {reason}{retry_detail} last_confirmed={p.stage}")
            if p.stage == WAIT_RESULT or [stage, reason] == ["journal", "pending-install"]:
                emit("Reconcile with recover using the same firmware and version.")
        case _:
            msg = "invalid Gateway error frame"
            raise ValueError(msg)


def transfer(
    uart: GatewayUart,
    firmware: ValidatedFirmware,
    chunk_size: int,
    emit: Callable[[str], None],
    *,
    recover: bool = False,
) -> bool:
    """Serve a send or reconciliation. Return only on a correlated terminal outcome."""
    image = firmware.image
    expected = (f"{image.size:08X}", f"{firmware.metadata.version:08X}", f"{image.crc32:08X}")
    p = _Progress()
    started = time.monotonic()
    trace = _Trace(emit, started, image, chunk_size)
    command = "R" if recover else "S"
    emit(f"note: {NOTE}")
    try:
        uart.write(command, *expected)
        trace.line(
            "TX",
            command,
            p.session,
            f"size={image.size} version={firmware.metadata.version} crc32={image.crc32:08X}",
        )
        while time.monotonic() - started < RUN_SECONDS:
            frame = uart.read()
            trace.frame(frame, p)
            match frame:
                case ["GET", *fields]:
                    _serve(uart, trace, p, fields)
                case ["ERROR" | "REMOTE", *_]:
                    _failed(frame, p, emit)
                    return False
                case ["VERIFIED", *fields] if recover or p.durable == image.size:
                    session = _terminal(fields, expected, p, historical=False)
                    emit(f"installation verified session={session}")
                    return True
                case ["HISTORICAL", *fields] if recover:
                    session = _terminal(fields, expected, p, historical=True)
                    emit(f"historical verified result session={session}")
                    return True
                case ["PAGE", *fields]:
                    _page(fields, p, emit, started, image)
                case _:
                    _stage(frame, p, emit)
        msg = "Gateway run deadline expired"
        raise TimeoutError(msg)
    except (OSError, ValueError) as exc:
        emit(f"Gateway exchange failed: {exc} last_confirmed={p.stage}")
        emit("For a pending install, reconnect and use recover with the same firmware and version.")
        return False
