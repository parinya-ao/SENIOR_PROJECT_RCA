"""Pre-build decisions: generated files must be current; derive the receiver identity."""

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from tools.contract.loader import load_contract
from tools.core.errors import ContractError
from tools.generation import application, image, service

RECEIVER = "receiver"
SENDER = "sender"
DEFAULT_VERSION = 1
VERSION_VARIABLE = "FOTA_VERSION"
BEHAVIOR_VARIABLE = "FOTA_BEHAVIOR"


@dataclass(frozen=True)
class BuildPlan:
    """What the hook injects into one build; ``None`` fields do not apply to the target."""

    build_id: str
    version: int | None
    behavior: str | None
    led_interval_ms: int | None


def _receiver_identity(environ: Mapping[str, str]) -> tuple[int, str]:
    try:
        version = int(environ.get(VERSION_VARIABLE, DEFAULT_VERSION))
    except ValueError as error:
        msg = f"{VERSION_VARIABLE} must be an integer"
        raise ContractError(msg) from error
    default = application.GOLDEN if version == 0 else application.behavior_for(max(version, 1))
    return version, environ.get(BEHAVIOR_VARIABLE, default)


def plan(root: Path, environment: str, environ: Mapping[str, str]) -> BuildPlan:
    """Fail on stale generated files; return the identity this build must carry."""
    problems = service.drift(root)
    if problems:
        msg = "generated files out of date, run `python -m tools generate`: " + "; ".join(problems)
        raise ContractError(msg)
    contract = load_contract(root)
    version = behavior = interval = payload = None
    if environment == RECEIVER:
        version, behavior = _receiver_identity(environ)
        interval = application.led_interval_ms(
            contract.led_slow_ms, contract.led_fast_ms, version, behavior
        )
    elif environment == SENDER:
        binary = root / "generated" / image.BINARY
        if not binary.exists():
            msg = f"missing {binary.name}; build the Receiver image first: python -m tools build"
            raise ContractError(msg)
        payload = hashlib.sha256(binary.read_bytes()).hexdigest()
    identity = {
        "environment": environment,
        "fingerprint": contract.fingerprint,
        "version": version,
        "behavior": behavior,
        "payload_sha256": payload,
    }
    build_id = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    return BuildPlan(build_id, version, behavior, interval)
