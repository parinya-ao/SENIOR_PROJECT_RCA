"""Validate and send a Receiver firmware image through the enrolled Gateway."""

import argparse
import hashlib
import json
import logging
import os
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from tools.adapters.board_discovery import port_for
from tools.adapters.commands import ROOT, port_unowned
from tools.adapters.sender_uart import PENDING, READY, GatewayUart
from tools.contract.loader import load_contract
from tools.contract.schema import Contract, integer, section
from tools.device_detection.evidence import DeviceRole
from tools.device_detection.hardware_registry import EnrolledDevice, load_hardware_registry
from tools.firmware.artifacts import ARTIFACTS
from tools.firmware.domain import FirmwareFormat, FirmwareMetadata, ValidatedFirmware
from tools.firmware.service import contract_mcu, validate_receiver
from tools.fota_hil import verified_artifacts
from tools.quality.host_tests import build_e2e
from tools.sender_transfer import transfer

DOCTOR = "doctor"
RECOVER = "recover"
CONFIRM = "yes"
LOST_RESULT = "lost-install-result"
FAULTS = ("lost-ack", "uart-disconnect", "sd-write", "boot-interruption", LOST_RESULT)
SIMULATED_SERIAL = bytes(range(1, 17))


def _approval(
    firmware: ValidatedFirmware,
    operation: str,
    contract: Contract,
    registry: Mapping[DeviceRole, EnrolledDevice],
) -> str:
    plan = {
        "operation": operation,
        "version": firmware.metadata.version,
        "sha256": firmware.image.sha256,
        "contract": contract.fingerprint,
        "pair": {role.value: board.serial_number.hex() for role, board in registry.items()},
    }
    return hashlib.sha256(json.dumps(plan, sort_keys=True).encode()).hexdigest()


def _arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--debug", action="store_true", help="Interactive upload: trace frames.")
    parser.add_argument("--image", metavar="NAME", help="Interactive upload: manifest HEX name.")
    commands = parser.add_subparsers(dest="operation", metavar="{doctor,send,recover}")
    commands.add_parser(DOCTOR, help="Check the enrolled Gateway without sending LoRa traffic.")
    send = commands.add_parser("send", help="Dry run unless given the exact approval digest.")
    recover = commands.add_parser(RECOVER, help="Reconcile the matching Gateway journal entry.")
    for command in (send, recover):
        command.add_argument("firmware", type=Path)
        command.add_argument("--version", type=int, required=True)
        mode = command.add_mutually_exclusive_group()
        mode.add_argument("--dry-run", action="store_true", help="Print the operation's digest.")
        mode.add_argument("--approve", metavar="DIGEST")
        if command is send:
            mode.add_argument("--simulate", action="store_true")
            send.add_argument("--fault", choices=FAULTS)
    args = parser.parse_args()
    if args.operation and (args.debug or args.image):
        parser.error("--debug and --image apply only to interactive upload")
    if getattr(args, "fault", None) and not args.simulate:
        parser.error("--fault requires --simulate")
    if args.operation == RECOVER and args.approve is None and not args.dry_run:
        parser.error("recover requires --approve DIGEST or --dry-run")
    return args


def _gateway_port() -> str:
    """Find the enrolled Gateway by its AVR serial and prove the adapter is usable."""
    name = port_for(DeviceRole.GATEWAY)
    port = Path(name)
    if not port.is_char_device() or not os.access(port, os.R_OK | os.W_OK):
        msg = f"enrolled Gateway adapter is absent or inaccessible at {port}"
        raise OSError(msg)
    if not port_unowned(name):
        msg = f"cannot establish exclusive access to the enrolled Gateway adapter at {port}"
        raise OSError(msg)
    return name


def _physical(  # noqa: PLR0913 -- one transport path for doctor, send and recover
    gateway: EnrolledDevice,
    firmware: ValidatedFirmware | None,
    chunk: int,
    emit: Callable[[str], None],
    *,
    recover: bool = False,
    require_ready: bool = False,
) -> bool:
    with GatewayUart(_gateway_port()) as uart:
        readiness = uart.handshake(gateway.serial_number)
        emit(f"Gateway UART identity and adapter verified readiness={readiness}")
        if readiness == "BUSY":  # noqa: PLR2004 -- UART readiness label
            msg = "Gateway is busy. Use doctor to check when the active exchange has finished."
            raise ValueError(msg)
        if readiness not in (READY, PENDING):
            msg = f"Gateway readiness is {readiness}"
            raise ValueError(msg)
        if readiness == PENDING and not recover and (firmware is not None or require_ready):
            msg = "Gateway has a pending install. Use recover with its exact firmware and version."
            raise ValueError(msg)
        if firmware is None:
            return True
        return transfer(uart, firmware, chunk, emit, recover=recover)


def _simulate(
    firmware: ValidatedFirmware, chunk: int, fault: str | None, emit: Callable[[str], None]
) -> bool:
    with tempfile.TemporaryDirectory(prefix="fota-simulation-") as folder:
        work = Path(folder)
        binary = build_e2e(work)
        expected = work / "expected.bin"
        expected.write_bytes(firmware.image.payload)
        argv = [
            str(binary),
            "--uart",
            str(expected),
            str(firmware.metadata.version),
            fault or "none",
        ]
        with GatewayUart("simulation", lambda *_: argv) as uart:
            uart.handshake(SIMULATED_SERIAL)
            passed = transfer(uart, firmware, chunk, emit)
            if fault == LOST_RESULT and not passed:
                uart.handshake(SIMULATED_SERIAL)
                return transfer(uart, firmware, chunk, emit, recover=True)
            return passed


def _context() -> tuple[Contract, Mapping[DeviceRole, EnrolledDevice], int]:
    contract = load_contract(ROOT)
    chunk = integer(section(contract.raw_config, "config", "protocol"), "protocol", "chunk_size")
    return contract, load_hardware_registry(), chunk


def _validated(
    path: Path,
    version: int,
    operation: str,
    contract: Contract,
    registry: Mapping[DeviceRole, EnrolledDevice],
) -> tuple[ValidatedFirmware, str]:
    metadata = FirmwareMetadata(version, FirmwareFormat.HEX, contract_mcu(contract) or "")
    firmware = validate_receiver(path, metadata, contract)
    return firmware, _approval(firmware, operation, contract, registry)


def _run(args: argparse.Namespace, emit: Callable[[str], None]) -> bool:
    contract, registry, chunk = _context()
    gateway = registry[DeviceRole.GATEWAY]
    if args.operation == DOCTOR:
        return _physical(gateway, None, chunk, emit)
    firmware, digest = _validated(args.firmware, args.version, args.operation, contract, registry)
    metadata = firmware.metadata
    if args.approve is not None and args.approve != digest:
        msg = "approval does not match this operation and firmware"
        raise PermissionError(msg)
    image = firmware.image
    emit(f"origin={image.start:#x} size={image.size} pages={image.page_count}")
    emit(f"crc32={image.crc32:08X} sha256={image.sha256} version={metadata.version}")
    if getattr(args, "simulate", False):
        return _simulate(firmware, chunk, args.fault, emit)
    if args.approve is None:
        emit(f"DRY RUN approval={digest}")
        return True
    return _physical(gateway, firmware, chunk, emit, recover=args.operation == RECOVER)


class _Clock(logging.Formatter):
    """Plain ASCII lines stamped with the time since the run began."""

    def __init__(self) -> None:
        super().__init__()
        self.started = time.monotonic()

    def format(self, record: logging.LogRecord) -> str:
        minutes, seconds = divmod(time.monotonic() - self.started, 60)
        line = f"[{int(minutes):02d}:{seconds:06.3f}] {record.levelname:<5} {record.getMessage()}"
        return line.encode("ascii", "replace").decode()


def _logger(debug: bool, log_dir: Path) -> tuple[logging.Logger, Path]:
    """Log to stdout (INFO, or DEBUG with --debug) and, always at DEBUG, to a file."""
    log_dir.mkdir(parents=True, exist_ok=True)
    path = log_dir / f"{datetime.now(UTC):%Y%m%dT%H%M%SZ}-upload.log"
    log = logging.getLogger("fota.upload")
    for old in log.handlers[:]:
        log.removeHandler(old)
        old.close()
    log.setLevel(logging.DEBUG)
    log.propagate = False
    clock = _Clock()
    stream = logging.StreamHandler(sys.stdout)
    stream.setLevel(logging.DEBUG if debug else logging.INFO)
    file = logging.FileHandler(path, encoding="ascii", errors="replace")
    for handler in (stream, file):
        handler.setFormatter(clock)
        log.addHandler(handler)
    return log, path


def _candidates(manifest: dict[str, Any], folder: Path) -> list[tuple[int, Path]]:
    rows = sorted(manifest["applications"].values(), key=lambda row: row["version"])
    return [
        (row["version"], folder / row["files"]["hex"]["file"]) for row in rows if row["version"]
    ]


def _select(
    log: logging.Logger,
    ask: Callable[[str], str],
    image: str | None,
    options: list[tuple[int, Path]],
) -> tuple[int, Path]:
    if image is not None:
        match = [option for option in options if option[1].name == Path(image).name]
        if not match:
            msg = f"image not in manifest: {image}"
            raise ValueError(msg)
        return match[0]
    for number, (version, path) in enumerate(options, 1):
        log.info("  %d) %s version=%d", number, path.name, version)
    answer = ask(f"Select firmware [1-{len(options)}]: ").strip()
    if not answer.isdecimal() or not 1 <= int(answer) <= len(options):
        msg = f"invalid selection {answer!r}"
        raise ValueError(msg)
    return options[int(answer) - 1]


def _upload(
    log: logging.Logger,
    ask: Callable[[str], str],
    image: str | None,
    folder: Path = ARTIFACTS,
) -> bool:
    """Select one manifest image, confirm once, then run the existing transfer."""
    manifest, manifest_sha = verified_artifacts(folder)
    log.info("Artifacts verified manifest_sha256=%s", manifest_sha)
    version, path = _select(log, ask, image, _candidates(manifest, folder))
    log.info("Firmware selected: %s version=%d", path.name, version)
    contract, registry, chunk = _context()
    firmware, digest = _validated(path, version, "send", contract, registry)
    shown = firmware.image
    log.info(
        "Firmware validation PASS size=%d pages=%d crc32=%08X sha256=%s",
        shown.size,
        shown.page_count,
        shown.crc32,
        shown.sha256,
    )
    log.info("approval=%s", digest)

    def emit(line: str) -> None:
        (log.debug if line.startswith("t=") else log.info)("%s", line)

    gateway = registry[DeviceRole.GATEWAY]
    _physical(gateway, None, chunk, emit, require_ready=True)
    try:
        confirmed = ask(
            f"Install version {version} ({path.name}) on the Receiver? Type {CONFIRM}: "
        )
    except EOFError:
        confirmed = ""
    if confirmed.strip() != CONFIRM:
        log.info("RESULT: CANCELLED")
        return False
    ok = _physical(gateway, firmware, chunk, emit)
    (log.info if ok else log.error)("RESULT: %s", "SUCCESS" if ok else "FAILURE")
    return ok


def _interactive(debug: bool, image: str | None) -> int:
    log, path = _logger(debug, ROOT / "logs/fota")
    log.info("Log file: %s", path)
    try:
        return int(not _upload(log, input, image))
    except (OSError, ValueError, PermissionError, subprocess.SubprocessError, EOFError) as exc:
        log.error("sender: %s", exc)
        return 1


def main() -> int:
    """Run the streaming Sender CLI."""
    args = _arguments()
    if args.operation is None:
        return _interactive(args.debug, args.image)
    prefix = "SIMULATED " if getattr(args, "simulate", False) else ""

    def emit(line: str) -> None:
        print(f"{prefix}{line}", flush=True)

    try:
        return int(not _run(args, emit))
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(f"{prefix}sender: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
