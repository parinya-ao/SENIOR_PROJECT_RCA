"""Serve the immutable image and report evidence from one Gateway UART run."""

import binascii
import re
import time
from collections.abc import Callable
from dataclasses import dataclass

from tools.adapters.sender_uart import GatewayUart
from tools.firmware.domain import FirmwareImage, ValidatedFirmware

RUN_SECONDS = 4 * 60 * 60
GATEWAY_READY = "gateway-ready"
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


def _serve(
    uart: GatewayUart, image: FirmwareImage, chunk_size: int, p: _Progress, fields: list[str]
) -> None:
    seq, offset, length = _hex_fields(fields)
    request = (seq, offset, length)
    if (
        (request != p.request and seq != p.request[0] + 1)
        or not 0 < length <= chunk_size
        or offset + length > image.size
    ):
        msg = "Gateway requested an invalid sequence or image range"
        raise ValueError(msg)
    if p.stage == GATEWAY_READY:
        p.stage = "sealing"
    p.request = request
    data = image.payload[offset : offset + length]
    uart.write("D", f"{seq:08X}", f"{binascii.crc32(data):08X}", data.hex().upper())


def _page(
    fields: list[str], p: _Progress, emit: Callable[[str], None], started: float, size: int
) -> None:
    durable, retries, latency = _hex_fields(fields)
    if not p.session or not 0 < durable <= size or durable < p.durable:
        msg = "invalid durable progress from Gateway"
        raise ValueError(msg)
    if durable > p.durable:
        p.durable = durable
        p.stage = "page-acknowledged"
        rate = durable / max(time.monotonic() - started, 0.001)
        emit(
            f"durable_bytes={durable} retries={retries} ack_ms={latency} throughput_Bps={rate:.1f}"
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
    try:
        uart.write("R" if recover else "S", *expected)
        while time.monotonic() - started < RUN_SECONDS:
            frame = uart.read()
            match frame:
                case ["GET", *fields]:
                    _serve(uart, image, chunk_size, p, fields)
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
                    _page(fields, p, emit, started, image.size)
                case _:
                    _stage(frame, p, emit)
        msg = "Gateway run deadline expired"
        raise TimeoutError(msg)
    except (OSError, ValueError) as exc:
        emit(f"Gateway exchange failed: {exc} last_confirmed={p.stage}")
        emit("For a pending install, reconnect and use recover with the same firmware and version.")
        return False
