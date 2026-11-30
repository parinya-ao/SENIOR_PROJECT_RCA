"""Read both exported canonical files and verify their shared fingerprint."""

import hashlib
import re
import tomllib
from pathlib import Path
from typing import Any

from tools.contract.derivation import derive_role
from tools.contract.schema import (
    Contract,
    FuseOffsets,
    PeripheralPower,
    SdLayout,
    boolean,
    integer,
    require_keys,
    section,
)
from tools.core.errors import ContractError
from tools.core.geometry import FlashGeometry

EXPORT_LINES = 4
ERASED_BYTE = 0xFF
_MARKER = b"# Source SHA256"
_COMMIT = re.compile(rb"# Upstream commit: ([0-9a-f]{40})")


def split_export(path: Path) -> tuple[bytes, bytes, str]:
    """Return the canonical body, fingerprint and upstream commit of one exported file."""
    lines = path.read_bytes().split(b"\n", EXPORT_LINES)
    commit = _COMMIT.fullmatch(lines[3]) if len(lines) == EXPORT_LINES + 1 else None
    if commit is None or not lines[2].startswith(_MARKER):
        msg = f"{path.name} must be exported from Simulation"
        raise ContractError(msg)
    return lines[EXPORT_LINES], lines[2].split(b": ", 1)[1], commit.group(1).decode("ascii")


def read_export(config_path: Path) -> tuple[dict[str, Any], dict[str, Any], str, str]:
    """Return both parsed tables, the verified fingerprint and the upstream commit.

    ``Any`` is confined to this TOML boundary; ``load_contract`` validates it.
    """
    config_body, fingerprint, commit = split_export(config_path)
    constraint_body, other, other_commit = split_export(config_path.with_name("constraint.toml"))
    digest = hashlib.sha256(config_body + constraint_body).hexdigest().encode()
    if fingerprint != other or commit != other_commit or digest != fingerprint:
        msg = "edited FOTA export; regenerate from Simulation"
        raise ContractError(msg)
    return (
        tomllib.loads(config_body.decode()),
        tomllib.loads(constraint_body.decode()),
        fingerprint.decode("ascii"),
        commit,
    )


def load_contract(root: Path) -> Contract:
    """Load, validate and derive the contract rooted at ``root``/config."""
    config, constraint, fingerprint, commit = read_export(root / "config/config.toml")
    flash = section(constraint, "constraint", "flash")
    require_keys(flash, "flash", frozenset({"bytes", "page_bytes"}))
    geometry = FlashGeometry(
        integer(flash, "flash", "bytes"), integer(flash, "flash", "page_bytes"), ERASED_BYTE
    )
    roles = section(constraint, "constraint", "roles")
    fuses = section(constraint, "constraint", "fuses")
    require_keys(fuses, "fuses", frozenset({"bodcfg_offset", "codesize_offset", "bootsize_offset"}))
    sd = section(constraint, "constraint", "sd")
    require_keys(sd, "sd", frozenset({"sector_bytes", "raw_partition_type"}))
    fota = section(config, "config", "fota")
    application = section(fota, "fota", "application")
    policy = section(fota, "fota", "policy")
    require_keys(policy, "fota.policy", frozenset({"anti_rollback"}))
    require_keys(
        constraint,
        "constraint",
        frozenset(
            {
                "mcu",
                "flash",
                "eeprom",
                "fuses",
                "roles",
                "sd",
                "radio",
                "peripherals",
            }
        ),
    )
    peripherals = section(constraint, "constraint", "peripherals")
    require_keys(peripherals, "peripherals", frozenset({"power"}))
    power = section(peripherals, "peripherals", "power")
    require_keys(power, "peripherals.power", frozenset({"lora", "sd", "gnss"}))
    return Contract(
        fingerprint=fingerprint,
        upstream_commit=commit,
        geometry=geometry,
        receiver=derive_role(
            "receiver", section(roles, "roles", "receiver"), geometry, embedded=False
        ),
        gateway=derive_role("gateway", section(roles, "roles", "gateway"), geometry, embedded=True),
        fuses=FuseOffsets(**{k: integer(fuses, "fuses", k) for k in sorted(fuses)}),
        sd=SdLayout(integer(sd, "sd", "sector_bytes"), integer(sd, "sd", "raw_partition_type")),
        power=PeripheralPower(
            boolean(power, "peripherals.power", "lora"),
            boolean(power, "peripherals.power", "sd"),
            boolean(power, "peripherals.power", "gnss"),
        ),
        led_slow_ms=integer(application, "fota.application", "slow_interval_ms"),
        led_fast_ms=integer(application, "fota.application", "fast_interval_ms"),
        anti_rollback=boolean(policy, "fota.policy", "anti_rollback"),
        raw_config=config,
        raw_constraint=constraint,
    )
