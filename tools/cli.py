"""Thin Typer entry point; every command calls an application service."""

import json
import os
import subprocess
from enum import StrEnum
from pathlib import Path
from typing import Annotated

import typer

from tools import bootstrap
from tools.hil_app import external_metadata, hil_app
from tools.core.errors import ContractError, FirmwareError
from tools.core.identity import DeviceRole
from tools.device_detection.hardware_registry import hardware_ports
from tools.firmware import artifacts, manifest
from tools.firmware.domain import FirmwareImage, FirmwareTarget
from tools.firmware.service import prepare_firmware, validate
from tools.generation import service as generation
from tools.quality import gate, host_tests

app = typer.Typer(no_args_is_help=True, help="FOTA toolchain.")
contract_app = typer.Typer(no_args_is_help=True, help="Canonical contract.")
firmware_app = typer.Typer(no_args_is_help=True, help="Firmware preparation.")
app.add_typer(hil_app, name="hil")
app.add_typer(contract_app, name="contract")
app.add_typer(firmware_app, name="firmware")

EXIT_REFUSED = 2


class Board(StrEnum):
    """Boards a developer can monitor."""

    SENDER = "sender"
    RECEIVER = "receiver"


# The hardware registry still names the Sender's board "gateway".
ENROLLED_KEY = {Board.SENDER: "gateway", Board.RECEIVER: "receiver"}
RoleOption = Annotated[DeviceRole, typer.Option("--role", help="Image consumer.")]


def _fail(error: Exception) -> typer.Exit:
    typer.echo(f"error: {error}", err=True)
    return typer.Exit(EXIT_REFUSED)


@app.command("generate")
def generate(
    check: Annotated[
        bool, typer.Option("--check", help="Read-only drift check; exit 1 when stale.")
    ] = False,
) -> None:
    """Write generated/ from the exported contract, or verify it is current."""
    try:
        if check:
            problems = generation.drift(bootstrap.PROJECT_ROOT)
            for problem in problems:
                typer.echo(problem, err=True)
            if problems:
                raise typer.Exit(1)
            typer.echo("generated files are current")
            return
        for path in generation.write(bootstrap.PROJECT_ROOT):
            typer.echo(f"wrote {path.relative_to(bootstrap.PROJECT_ROOT)}")
    except ContractError as error:
        raise _fail(error) from error


@app.command("build")
def build(
    campaign: Annotated[
        int,
        typer.Option("--campaign", min=artifacts.MIN_CAMPAIGN, help="Highest version to install."),
    ] = artifacts.MIN_CAMPAIGN,
) -> None:
    """Build Golden, Receiver versions 1..N, their Sender images and the bootloader."""
    try:
        artifacts.build_set(campaign)
    except (ContractError, FirmwareError) as error:
        raise _fail(error) from error


@contract_app.command("check")
def contract_check() -> None:
    """Verify the exported contract fingerprint and print derived geometry."""
    try:
        loaded = bootstrap.contract()
    except ContractError as error:
        raise _fail(error) from error
    receiver, gateway = loaded.receiver, loaded.gateway
    boot = receiver.boot_region
    report = {
        "fingerprint": loaded.fingerprint,
        "receiver": {
            "boot_bytes": boot.size if boot else 0,
            "app_start": receiver.app_region.start,
            "app_end": receiver.app_region.end,
            "app_pages": loaded.geometry.pages(receiver.app_region.size),
            "bootsize_fuse": receiver.bootsize_fuse,
            "codesize_fuse": receiver.codesize_fuse,
        },
        "gateway": {
            "image_capacity": gateway.image_source.size if gateway.image_source else 0,
            "has_bootloader": gateway.has_bootloader,
            "has_sd": gateway.has_sd,
        },
    }
    typer.echo(json.dumps(report, indent=2))


def _prepare(source: Path, role: DeviceRole) -> FirmwareImage:
    try:
        target = FirmwareTarget.for_role(bootstrap.contract(), role)
        return prepare_firmware(source, target)
    except (ContractError, FirmwareError, OSError) as error:
        raise _fail(error) from error


@firmware_app.command("inspect")
def firmware_inspect(source: Path, role: RoleOption = DeviceRole.RECEIVER) -> None:
    """Validate a HEX file and print its derived facts; writes nothing."""
    typer.echo(json.dumps(manifest.facts(_prepare(source, role)), indent=2))


@firmware_app.command("validate")
def firmware_validate(
    source: Path,
    version: Annotated[int, typer.Option("--version", help="Firmware version.")],
    base: Annotated[str | None, typer.Option("--base", help="BIN base address.")] = None,
    build_id: Annotated[str | None, typer.Option("--build-id", help="Image build id.")] = None,
) -> None:
    """Validate an external HEX or BIN for the Receiver and Gateway; writes nothing."""
    try:
        contract = bootstrap.contract()
        metadata = external_metadata(
            source, version, build_id, None if base is None else int(base, 0), contract
        )
        firmware = validate(source, metadata, contract)
    except (ContractError, FirmwareError, OSError, ValueError) as error:
        raise _fail(error) from error
    typer.echo(json.dumps(manifest.facts(firmware.image), indent=2))


@firmware_app.command("prepare")
def firmware_prepare(
    source: Path,
    role: RoleOption = DeviceRole.RECEIVER,
    out: Annotated[
        Path | None, typer.Option(help="Directory for firmware.bin and manifest.")
    ] = None,
) -> None:
    """Validate a HEX file; with --out also publish the .bin and manifest atomically."""
    image = _prepare(source, role)
    entry = manifest.facts(image)
    if out is not None:
        try:
            manifest.publish(out / "firmware.bin", image.payload)
            manifest.publish(out / "manifest.json", manifest.serialise(entry))
        except (FirmwareError, OSError) as error:
            raise _fail(error) from error
    typer.echo(manifest.serialise(entry).decode(), nl=False)


@app.command("lint")
def lint() -> None:
    """Read-only Python and C++ style, format and type checks."""
    raise typer.Exit(gate.exit_code(gate.run(gate.lint_steps())))


@app.command("test")
def test(
    host_only: Annotated[bool, typer.Option("--host-only", help="Skip pytest.")] = False,
    artifacts: Annotated[
        bool, typer.Option("--artifacts", help="Also run e2e with the built Receiver binaries.")
    ] = False,
) -> None:
    """Host C++ tests under ASan/UBSan, then pytest."""
    try:
        host_tests.run(artifacts=artifacts)
    except (FirmwareError, OSError, subprocess.CalledProcessError) as error:
        raise _fail(error) from error
    if not host_only:
        raise typer.Exit(gate.exit_code(gate.run([gate.test_steps()[1]])))


@app.command("check")
def check() -> None:
    """Run the whole offline gate; any failing step fails it. Never touches hardware."""
    raise typer.Exit(gate.exit_code(gate.run(gate.check_steps())))


@app.command("debug")
def debug(board: Annotated[Board, typer.Argument(help="Board to monitor.")]) -> None:
    """Open the read-only UPDI serial monitor of the enrolled board."""
    ports = hardware_ports(bootstrap.PROJECT_ROOT / "hardware" / "enrollment.toml")
    key = ENROLLED_KEY[board]
    if key not in ports:
        msg = f"no enrolled port for {board.value}"
        raise _fail(ContractError(msg))
    monitor = bootstrap.PROJECT_ROOT / "third_party/upditerm/upditerm.py"
    argv = ["uv", "run", "--locked", "--no-project", "python", str(monitor), ports[key], "38400"]
    os.execvp(argv[0], argv)  # noqa: S606 -- hand the terminal to the monitor
