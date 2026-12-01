"""Validate and send a Receiver firmware image through the enrolled Gateway."""

import argparse
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from collections.abc import Callable, Mapping
from pathlib import Path

from tools.adapters.board_discovery import port_for
from tools.adapters.commands import ROOT, port_unowned
from tools.adapters.sender_uart import PENDING, READY, GatewayUart
from tools.contract.loader import load_contract
from tools.contract.schema import Contract, integer, section
from tools.device_detection.evidence import DeviceRole
from tools.device_detection.hardware_registry import EnrolledDevice, load_hardware_registry
from tools.firmware.domain import FirmwareFormat, FirmwareMetadata, ValidatedFirmware
from tools.firmware.service import contract_mcu, validate_receiver
from tools.quality.host_tests import build_e2e
from tools.sender_transfer import transfer

DOCTOR = "doctor"
RECOVER = "recover"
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
    commands = parser.add_subparsers(dest="operation", required=True)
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


def _physical(
    gateway: EnrolledDevice,
    firmware: ValidatedFirmware | None,
    chunk: int,
    emit: Callable[[str], None],
    *,
    recover: bool = False,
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
        if firmware is None:
            return True
        if readiness == PENDING and not recover:
            msg = "Gateway has a pending install. Use recover with its exact firmware and version."
            raise ValueError(msg)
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


def _run(args: argparse.Namespace, emit: Callable[[str], None]) -> bool:
    contract = load_contract(ROOT)
    registry = load_hardware_registry()
    gateway = registry[DeviceRole.GATEWAY]
    chunk = integer(section(contract.raw_config, "config", "protocol"), "protocol", "chunk_size")
    if args.operation == DOCTOR:
        return _physical(gateway, None, chunk, emit)
    metadata = FirmwareMetadata(args.version, FirmwareFormat.HEX, contract_mcu(contract) or "")
    firmware = validate_receiver(args.firmware, metadata, contract)
    digest = _approval(firmware, args.operation, contract, registry)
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


def main() -> int:
    """Run the streaming Sender CLI."""
    args = _arguments()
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
