"""Thin Typer entry point; every command calls an application service."""

import json
from pathlib import Path
from typing import Annotated

import typer

from tools import bootstrap
from tools.core.errors import ContractError, FirmwareError
from tools.core.identity import DeviceRole
from tools.firmware import artifacts, manifest
from tools.firmware.domain import FirmwareImage, FirmwareTarget
from tools.firmware.service import prepare_firmware
from tools.generation import service as generation

app = typer.Typer(no_args_is_help=True, help="FOTA toolchain.")
contract_app = typer.Typer(no_args_is_help=True, help="Canonical contract.")
firmware_app = typer.Typer(no_args_is_help=True, help="Firmware preparation.")
app.add_typer(contract_app, name="contract")
app.add_typer(firmware_app, name="firmware")

EXIT_REFUSED = 2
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
