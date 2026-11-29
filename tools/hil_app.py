"""Typer commands of the hardware-in-the-loop bench; every result streams to the terminal."""

import json
import os
from argparse import Namespace
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Annotated

import typer
from rich.console import Console

from tools import fota_doctor, fota_hil, fota_lab
from tools.adapters import commands
from tools.adapters.avrdude import read_identity
from tools.adapters.capture import Capture
from tools.contract.loader import load_contract
from tools.core.errors import FirmwareError
from tools.device_detection.evidence import DeviceRole
from tools.device_detection.firmware_events import CapturedLine, StreamKind
from tools.device_detection.hardware_registry import EnrolledDevice, load_hardware_registry
from tools.contract.schema import Contract
from tools.firmware.deploy import (
    DeploymentPlan,
    DeploymentTarget,
    DeployProgress,
    DeployStatus,
    plan_digest,
    prepare,
    require_approval,
)
from tools.firmware.domain import FirmwareFormat, FirmwareMetadata, ValidatedFirmware
from tools.firmware.service import contract_mcu, validate
from tools.fota_backup import BACKUP_ROOT
from tools.fota_backup import take as take_backup
from tools.fota_gateway import deploy_external
from tools.fota_monitor import sink_for, watch
from tools.fota_render import Level, Renderer
from tools.fota_smoke import SmokeResult, layout_blocked, smoke_results
from tools.fota_scenarios import (
    Capability,
    Scenario,
    blocked_reason,
    default_capabilities,
    select,
)

ROOT = Path(__file__).resolve().parents[1]
EXIT_BLOCKED = 2
WRITE_RANGE = "write_range"
ROLE_KEYS = {"sender": "gateway", "receiver": "receiver"}
CAMPAIGN_EXECUTOR = "campaign"
EXIT_INTERRUPTED = 130
Approval = Annotated[str | None, typer.Option("--approval", help="Approved plan digest.")]
BackupRoot = Annotated[Path, typer.Option("--backup-root", help="Verified backup directory.")]
Suite = Annotated[str | None, typer.Option("--suite", help="smoke|e2e|rf|recovery|security|all")]
Case = Annotated[str | None, typer.Option("--case", help="One named scenario case.")]
Verbosity = Annotated[str, typer.Option("--verbosity", help="INFO, DEBUG or TRACE.")]

hil_app = typer.Typer(no_args_is_help=True, help="FOTA hardware-in-the-loop (needs approval).")


def _renderer(scenario: str, level: Level = Level.INFO) -> Renderer:
    return Renderer(Console(highlight=False, soft_wrap=True), level, scenario)


def _level(name: str) -> Level:
    try:
        return Level[name.upper()]
    except KeyError as exc:
        msg = f"verbosity must be one of {', '.join(level.name for level in Level)}"
        raise typer.BadParameter(msg) from exc


def _accessible(path: str) -> bool:
    return os.access(path, os.R_OK | os.W_OK)


def _capabilities() -> frozenset[Capability]:
    registry = load_hardware_registry()
    return default_capabilities(
        uart_access=all(_accessible(e.port_path) for e in registry.values())
    )


def _report(out: Renderer, checks: list[fota_doctor.Check]) -> None:
    for check in checks:
        out.status(check.status, check.name, check.detail)


def _static_checks() -> list[fota_doctor.Check]:
    registry = load_hardware_registry()
    checks = fota_doctor.tool_checks()
    try:
        _, manifest_hash = fota_hil.verified_artifacts()
        checks.append(
            fota_doctor.Check("PASS", "IMAGE", f"artifact manifest {manifest_hash[:12]}", "HOST")
        )
    except (OSError, ValueError, KeyError) as exc:
        checks.append(fota_doctor.Check("FAIL", "IMAGE", str(exc), "HOST"))
    contract = load_contract(ROOT)
    checks.append(
        fota_doctor.Check(
            "PASS",
            "CONTRACT",
            f"flash {contract.geometry.flash_bytes} page {contract.geometry.page_bytes}",
        )
    )
    held = commands.check_port_owners(commands.terminal_emit)
    by_path = {
        entry.port_path: fota_doctor.PROGRAMMER_ROLE[role] for role, entry in registry.items()
    }
    checks.extend(
        fota_doctor.adapter_checks(registry, _accessible, lambda path: by_path[path] not in held)
    )
    return checks


@hil_app.command("doctor")
def doctor(probe: bool = False, approval: Approval = None) -> None:
    """Check the bench; --probe reads identity, fuses, layout and firmware after approval."""
    out = _renderer("doctor")
    checks = _static_checks()
    _report(out, checks)
    registry = load_hardware_registry()
    if probe and not any(check.status == fota_doctor.Verdict.BLOCKED for check in checks):
        digest = fota_hil.digest(fota_doctor.probe_plan(registry))
        if approval is None:
            out.status("INFO", "HIL", f"Approval digest {digest}")
            raise typer.Exit(EXIT_BLOCKED)
        bench = fota_doctor.Bench(registry, load_contract(ROOT), _images())
        probed = fota_doctor.probe(commands.terminal_emit, bench, approval)
        _report(out, probed)
        checks += probed
    raise typer.Exit(fota_doctor.exit_code(checks))


def _serials(registry: Mapping[DeviceRole, EnrolledDevice]) -> dict[str, str]:
    return {role.value: entry.serial_number.hex() for role, entry in registry.items()}


@hil_app.command("session")
def session(approval: Approval = None) -> None:
    """Print the digest of the bounded session approval; it covers diagnostics, never writes."""
    out = _renderer("session")
    content = fota_hil.session_plan(_serials(load_hardware_registry()))
    digest = fota_hil.digest(content)
    if approval is None:
        out.status("INFO", "HIL", f"Approval digest {digest}")
        raise typer.Exit(EXIT_BLOCKED)
    fota_hil.authorize(approval, content)
    out.status("PASS", "HIL", "session covers read-only diagnostics, resets and monitoring")


@hil_app.command("identify")
def identify(role: str, approval: Approval = None) -> None:
    """Read signature, serial number, fuses and lock bits of one board; never writes."""
    out = _renderer("identify")
    registry = load_hardware_registry()
    canonical = DeviceRole.from_legacy(ROLE_KEYS[role])
    if canonical is None:
        raise typer.BadParameter("role must be sender or receiver")
    content = fota_doctor.identity_plan(registry, canonical)
    if approval is None:
        out.status("INFO", "HIL", f"Approval digest {fota_hil.digest(content)}")
        raise typer.Exit(EXIT_BLOCKED)
    fota_hil.authorize_session(approval, content, _serials(registry))
    held = commands.check_port_owners(commands.terminal_emit)
    if held:
        out.status("BLOCK", "HIL", f"adapter already owned: {', '.join(held)}")
        raise typer.Exit(EXIT_BLOCKED)
    try:
        found = read_identity(commands.terminal_emit, ROLE_KEYS[role])
    except ValueError as exc:
        out.status("FAIL", "HIL", str(exc))
        raise typer.Exit(1) from exc
    checks = fota_doctor.identity_checks(found, registry[canonical])
    _report(out, checks)
    raise typer.Exit(fota_doctor.exit_code(checks))


def _scenario_line(item: Scenario, reason: str | None) -> str:
    verdict = f"BLOCKED {reason}" if reason else "RUNNABLE"
    return f"{item.id} {item.case} {verdict}"


@hil_app.command("list")
def list_scenarios(suite: Suite = None) -> None:
    """List scenarios with what the current bench can run."""
    out = _renderer("list")
    available = _capabilities()
    for item in select(suite or "all", None):
        reason = blocked_reason(item, available)
        out.status("BLOCK" if reason else "INFO", item.suite.upper(), _scenario_line(item, reason))


@hil_app.command("plan")
def plan(suite: Suite = None, case: Case = None) -> None:
    """Show the selected scenarios and the digest an approval must carry."""
    out = _renderer("plan")
    try:
        chosen = select(suite, case)
    except ValueError as exc:
        out.status("BLOCK", "HIL", str(exc))
        raise typer.Exit(EXIT_BLOCKED) from exc
    available = _capabilities()
    for item in chosen:
        reason = blocked_reason(item, available)
        out.status("BLOCK" if reason else "INFO", item.suite.upper(), _scenario_line(item, reason))
    content = run_plan(chosen)
    fota_hil.note(commands.terminal_emit, "plan", content)
    out.status("INFO", "HIL", f"Approval digest {fota_hil.digest(content)}")


def _is_campaign(chosen: tuple[Scenario, ...]) -> bool:
    return bool(chosen) and all(item.executor == CAMPAIGN_EXECUTOR for item in chosen)


def run_plan(chosen: tuple[Scenario, ...]) -> dict[str, object]:
    """Describe what a run approval covers: bench evidence or the full FOTA campaign."""
    ids = tuple(item.id for item in chosen)
    if _is_campaign(chosen):
        manifest, manifest_hash = fota_hil.verified_artifacts()
        return fota_hil.hil_plan(manifest, manifest_hash, ids)
    content = fota_doctor.probe_plan(load_hardware_registry())
    return content | {"scenarios": list(ids)}


def _images() -> dict[int, bytes]:
    manifest, _ = fota_hil.verified_artifacts()
    return {
        int(version): fota_hil.exact_hex(row, tuple(row[WRITE_RANGE]))[1]
        for version, row in manifest["applications"].items()
        if WRITE_RANGE in row
    }


def monitor_plan(*, reset: bool = False) -> dict[str, object]:
    """Describe the attach an approval covers; a reset is part of the plan only when asked."""
    operation = "UPDI terminal attach per selected board, no reset, receive only"
    if reset:
        operation = "UPDI terminal attach per selected board with one target reset, receive only"
    return {
        "serials": {
            role.value: entry.serial_number.hex()
            for role, entry in load_hardware_registry().items()
        },
        "operations": [operation],
        "writes": [],
    }


@hil_app.command("monitor")
def monitor(
    role: Annotated[
        str | None, typer.Option("--role", help="sender or receiver; default both.")
    ] = None,
    seconds: Annotated[
        float | None, typer.Option("--seconds", help="Stop after this long.")
    ] = None,
    reset: Annotated[bool, typer.Option("--reset", help="Reset each board once.")] = False,
    verbosity: Verbosity = "DEBUG",
    approval: Approval = None,
) -> None:
    """Stream both boards live; Ctrl+C stops with exit 130."""
    out = _renderer("monitor", _level(verbosity))
    content = monitor_plan(reset=reset)
    if approval is None:
        out.status("INFO", "HIL", f"Approval digest {fota_hil.digest(content)}")
        raise typer.Exit(EXIT_BLOCKED)
    fota_hil.authorize_session(approval, content, _serials(load_hardware_registry()))
    roles = tuple(ROLE_KEYS.values()) if role is None else (ROLE_KEYS[role],)
    held = commands.check_port_owners(commands.terminal_emit)
    if held:
        out.status("BLOCK", "HIL", f"adapter already owned: {', '.join(held)}")
        raise typer.Exit(EXIT_BLOCKED)
    capture = Capture(commands.enrolled_ports(), sink_for(out))
    try:
        code = watch(capture, roles, seconds, reset=reset)
    except OSError as exc:
        out.status("FAIL", "HIL", str(exc))
        raise typer.Exit(1) from exc
    latency = out.p95_latency_ns()
    out.status(
        "INFO", "HIL", f"p95 display latency ns {latency if latency is not None else 'UNAVAILABLE'}"
    )
    raise typer.Exit(code)


@hil_app.command("provision")
def provision(
    sd_device: Annotated[Path | None, typer.Option("--sd-device")] = None,
    key_file: Annotated[Path | None, typer.Option("--key-file")] = None,
    apply: Annotated[bool, typer.Option("--apply", help="Write after approval.")] = False,
    approval: Approval = None,
) -> None:
    """Prepare (default) or apply the approved Receiver provisioning."""
    args = Namespace(
        mode="provision" if apply else "prepare-provision",
        bench_ready=True,
        approval=approval,
        sd_device=sd_device,
        key_file=key_file,
        led_capture=None,
    )
    status, reason = fota_hil.execute(commands.terminal_emit, args)
    typer.echo(f"{status} {reason}")
    raise typer.Exit(0 if status == fota_doctor.Verdict.PASSED else EXIT_BLOCKED)


def _verdict(item: Scenario, smoke: dict[str, SmokeResult], receiver_blocked: bool) -> SmokeResult:
    reason = blocked_reason(item, _capabilities())
    if reason is not None:
        return SmokeResult(item.id, fota_doctor.Verdict.BLOCKED, reason)
    if item.id in smoke:
        return smoke[item.id]
    if receiver_blocked:
        return SmokeResult(
            item.id, fota_doctor.Verdict.BLOCKED, "Receiver boot layout is not provisioned"
        )
    return SmokeResult(
        item.id, fota_doctor.Verdict.NOT_EXECUTED, "no executor is wired for this scenario"
    )


def _campaign(out: Renderer, chosen: tuple[Scenario, ...], approval: str) -> int:
    ids = tuple(item.id for item in chosen)
    args = Namespace(
        mode=fota_hil.RUN, bench_ready=True, approval=approval, led_capture=None, scenarios=ids
    )
    try:
        status, reason = fota_hil.execute(commands.terminal_emit, args)
    except KeyboardInterrupt:
        out.status("WARN", "HIL", "interrupted; check for an active session")
        return EXIT_INTERRUPTED
    except (FileNotFoundError, PermissionError, BlockingIOError) as exc:
        status, reason = fota_doctor.Verdict.BLOCKED, str(exc)
    except (OSError, ValueError, KeyError, TimeoutError) as exc:
        status, reason = fota_doctor.Verdict.FAIL, str(exc)
    out.status(str(status), "HIL", f"campaign {reason} log_files=0")
    if status == fota_doctor.Verdict.PASSED:
        return 0
    return EXIT_BLOCKED if status == fota_doctor.Verdict.BLOCKED else 1


@hil_app.command("run")
def run(suite: Suite = None, case: Case = None, approval: Approval = None) -> None:
    """Gather read-only bench evidence, or run the FOTA campaign, for the selected scenarios."""
    out = _renderer("run")
    try:
        chosen = select(suite, case)
    except ValueError as exc:
        out.status("BLOCK", "HIL", str(exc))
        raise typer.Exit(EXIT_BLOCKED) from exc
    content = run_plan(chosen)
    if approval is None:
        out.status("INFO", "HIL", f"Approval digest {fota_hil.digest(content)}")
        raise typer.Exit(EXIT_BLOCKED)
    fota_hil.authorize(approval, content)
    if _is_campaign(chosen):
        raise typer.Exit(_campaign(out, chosen, approval))
    checks = _static_checks()
    _report(out, checks)
    if any(check.status != fota_doctor.Verdict.PASSED for check in checks):
        raise typer.Exit(fota_doctor.exit_code(checks) or EXIT_BLOCKED)
    bench = fota_doctor.Bench(load_hardware_registry(), load_contract(ROOT), _images())
    probed = fota_doctor.read_bench(commands.terminal_emit, bench)
    _report(out, probed)
    owners = commands.check_port_owners(commands.terminal_emit)
    smoke = {item.id: item for item in smoke_results([*checks, *probed], owners)}
    receiver_blocked = layout_blocked(probed)
    results = [_verdict(item, smoke, receiver_blocked) for item in chosen]
    for item, result in zip(chosen, results, strict=True):
        out.status(result.verdict.value, item.id, f"{item.case}: {result.detail}")
    counts = {v: sum(r.verdict is v for r in results) for v in fota_doctor.Verdict}
    out.status(
        "INFO", "HIL", " ".join(f"{v.value}={n}" for v, n in counts.items()) + " log_files=0"
    )
    worst = [r.verdict for r in results]
    code = (
        1
        if fota_doctor.Verdict.FAIL in worst
        else (0 if set(worst) <= {fota_doctor.Verdict.PASSED} else EXIT_BLOCKED)
    )
    raise typer.Exit(code)


def external_metadata(
    source: Path, version: int, build_id: str | None, base: int | None, contract: Contract
) -> FirmwareMetadata:
    """Describe an external image; the suffix names the container and a BIN base defaults to APP."""
    form = {".hex": FirmwareFormat.HEX, ".bin": FirmwareFormat.BIN}.get(source.suffix.lower())
    if form is None:
        msg = "firmware must be a .hex or .bin file"
        raise FirmwareError(msg)
    origin = contract.receiver.app_region.start
    return FirmwareMetadata(
        version=version,
        format=form,
        mcu=contract_mcu(contract) or "",
        base_address=(origin if base is None else base) if form is FirmwareFormat.BIN else None,
        build_id=build_id,
    )


def _deploy(out: Renderer, firmware: ValidatedFirmware, plan: DeploymentPlan, approval: str) -> int:
    try:
        require_approval(plan, firmware, approval)
        held = commands.check_port_owners(commands.terminal_emit)
        if held:
            out.status("BLOCK", "DEPLOY", f"adapter already owned: {', '.join(held)}")
            return EXIT_BLOCKED

        def show(progress: DeployProgress) -> None:
            out.status("INFO", progress.stage.name, progress.detail)

        result = deploy_external(commands.terminal_emit, firmware, plan, approval, show)
    except PermissionError as exc:
        out.status("BLOCK", "DEPLOY", str(exc))
        return EXIT_BLOCKED
    except KeyboardInterrupt:
        out.status("WARN", "DEPLOY", "interrupted; check for an active session")
        return EXIT_INTERRUPTED
    except (OSError, ValueError, KeyError) as exc:
        out.status("FAIL", "DEPLOY", str(exc))
        return 1
    out.status(
        result.status.value, "DEPLOY", result.reason or f"sender build {result.sender_build_id}"
    )
    return 0 if result.status is DeployStatus.PASSED else 1


@hil_app.command("deploy")
def deploy_command(
    source: Path,
    version: Annotated[int, typer.Option("--version", help="Firmware version to install.")],
    active_version: Annotated[int, typer.Option("--active-version", help="Version now installed.")],
    build_id: Annotated[str | None, typer.Option("--build-id", help="Image build id.")] = None,
    approval: Approval = None,
) -> None:
    """Install an external HEX/BIN through the Gateway after approval; the Receiver is read back."""
    out = _renderer("deploy")
    contract = load_contract(ROOT)
    registry = load_hardware_registry()
    try:
        firmware = validate(
            source, external_metadata(source, version, build_id, None, contract), contract
        )
        target = DeploymentTarget(
            active_version,
            registry[DeviceRole.TRACKER].serial_number.hex(),
            registry[DeviceRole.GATEWAY].serial_number.hex(),
        )
        plan = prepare(firmware, target, contract)
    except (FirmwareError, OSError) as exc:
        out.status("BLOCK", "DEPLOY", str(exc))
        raise typer.Exit(EXIT_BLOCKED) from exc
    fota_hil.note(commands.terminal_emit, "deploy-plan", asdict(plan))
    if approval is None:
        out.status("INFO", "DEPLOY", f"Approval digest {plan_digest(plan)}")
        raise typer.Exit(EXIT_BLOCKED)
    raise typer.Exit(_deploy(out, firmware, plan, approval))


@hil_app.command("backup")
def backup(role: str, approval: Approval = None) -> None:
    """Read the whole board twice, store it privately and print the SHA-256 of every memory."""
    out = _renderer("backup")
    registry = load_hardware_registry()
    canonical = DeviceRole.from_legacy(ROLE_KEYS[role])
    if canonical is None:
        raise typer.BadParameter("role must be sender or receiver")
    content = {
        "role": canonical.value,
        "serial": registry[canonical].serial_number.hex(),
        "operations": ["UPDI entry and reset", "two full reads of every memory", "host files only"],
        "writes": [],
    }
    if approval is None:
        out.status("INFO", "HIL", f"Approval digest {fota_hil.digest(content)}")
        raise typer.Exit(EXIT_BLOCKED)
    fota_hil.authorize_session(approval, content, _serials(registry))
    held = commands.check_port_owners(commands.terminal_emit)
    if held:
        out.status("BLOCK", "HIL", f"adapter already owned: {', '.join(held)}")
        raise typer.Exit(EXIT_BLOCKED)
    try:
        hashes = take_backup(commands.terminal_emit, ROLE_KEYS[role], registry[canonical])
    except (OSError, ValueError) as exc:
        out.status("FAIL", "BACKUP", str(exc))
        raise typer.Exit(1) from exc
    for name, value in hashes.items():
        out.status("PASS", "BACKUP", f"{name} sha256 {value}")


@hil_app.command("lab-flash")
def lab_flash(approval: Approval = None, backup_root: BackupRoot = BACKUP_ROOT) -> None:
    """Write the lab SD probe image to the Receiver after approval."""
    out = _renderer("lab-flash")
    try:
        plan = fota_lab.lab_plan(root=backup_root)
    except (OSError, ValueError) as exc:
        out.status("BLOCK", "LAB", f"cannot prepare original Receiver image or backup: {exc}")
        raise typer.Exit(EXIT_BLOCKED) from exc
    fota_hil.note(commands.terminal_emit, "lab-plan", dict(plan))
    if approval is None:
        out.status("INFO", "LAB", f"Approval digest {fota_hil.digest(dict(plan))}")
        raise typer.Exit(EXIT_BLOCKED)
    try:
        fota_lab.flash_lab(commands.terminal_emit, approval, root=backup_root)
    except PermissionError as exc:
        out.status("BLOCK", "LAB", str(exc))
        raise typer.Exit(EXIT_BLOCKED) from exc
    except (OSError, ValueError) as exc:
        out.status("FAIL", "LAB", str(exc))
        raise typer.Exit(1) from exc
    out.status("PASS", "LAB", "lab image written and read back; protected memory unchanged")


@hil_app.command("lab-backup")
def lab_backup(backup_root: BackupRoot = BACKUP_ROOT) -> None:
    """Verify the original Receiver and privately back up its memory without board writes."""
    out = _renderer("lab-backup")
    try:
        target = fota_lab.original_receiver()
        hashes = fota_lab.backup_original(commands.terminal_emit, target, backup_root)
    except (OSError, ValueError) as exc:
        out.status("BLOCK", "LAB", str(exc))
        raise typer.Exit(EXIT_BLOCKED) from exc
    out.status("PASS", "LAB", f"{target.serial_number.hex()} BOOTSIZE=0x00")
    for name, value in hashes.items():
        out.status("PASS", "BACKUP", f"{name} sha256 {value}")


@contextmanager
def _sd_capture(out: Renderer, target: EnrolledDevice, image: str) -> Iterator[Capture]:
    folder = ROOT / "artifacts" / "sd-lab"
    folder.mkdir(parents=True, exist_ok=True)
    render = sink_for(out)
    with (
        NamedTemporaryFile(mode="w", dir=folder, suffix=".jsonl", delete=False) as transcript,
        Path(transcript.name).with_suffix(".stdout").open("xb") as stdout,
        Path(transcript.name).with_suffix(".stderr").open("xb") as stderr,
    ):
        out.status("INFO", "LAB", f"evidence {transcript.name}")

        def record(value: object) -> None:
            transcript.write(json.dumps(value) + "\n")
            transcript.flush()

        record(
            {
                "start_utc": datetime.now(UTC).isoformat(),
                "serial": target.serial_number.hex(),
                "port": target.port_path,
                "image_sha256": image,
                "attach": "AVRDUDE verification reset before the live monitor",
            }
        )
        last_stage = None

        def sink(line: CapturedLine) -> None:
            nonlocal last_stage
            record(asdict(line))
            if line.stream is StreamKind.STDOUT and line.text.startswith("[RECEIVER] SD_"):
                if line.text.startswith(("[RECEIVER] SD_IN ", "[RECEIVER] SD_OUT ")):
                    return
                last_stage = line.text
            if line.stream is not StreamKind.HOST:
                render(line)

        def raw_sink(_role: str, kind: StreamKind, data: bytes) -> None:
            stream = stdout if kind is StreamKind.STDOUT else stderr
            stream.write(data)
            stream.flush()

        capture = Capture({fota_lab.ROLE: target.port_path}, sink, raw_sink=raw_sink)
        try:
            capture.connect(fota_lab.ROLE)
            if not capture.wait(
                lambda: fota_lab.BOOT_MESSAGE in capture.fresh_lines(fota_lab.ROLE, 0),
                fota_lab.COMMAND_SECONDS,
            ):
                msg = "verified lab image did not report ready after programmer attach"
                raise OSError(msg)
            yield capture
        finally:
            code = capture.close(fota_lab.ROLE)
            record(
                {
                    "end_utc": datetime.now(UTC).isoformat(),
                    "monitor_exit": code,
                    "last_stage": last_stage,
                }
            )
        if code != 0 or capture.integrity(fota_lab.ROLE).overflowed:
            msg = f"UPDI capture incomplete, monitor exit {code}"
            raise OSError(msg)


@hil_app.command("lab-sd")
def lab_sd(
    mode: Annotated[str, typer.Argument()] = "probe",
    approval: Approval = None,
    trial: Annotated[int, typer.Option(min=1, max=fota_lab.MAX_TRIAL)] = 1,
) -> None:
    """Check 512 bytes on the original Receiver or run a named diagnostic."""
    out = _renderer("lab-sd", Level.TRACE)
    check_mode = "check"
    write_mode = "write"
    stream_mode = "stream"
    diagnostics = {"missing": "n", "power": "p", "reference-pullup": "R"}
    if mode not in {check_mode, "probe", stream_mode, write_mode, *diagnostics}:
        msg = f"unknown SD lab mode: {mode}"
        raise typer.BadParameter(msg)
    try:
        target = fota_lab.original_receiver()
        image = fota_lab.verify_installed(commands.terminal_emit, target)
        if mode == check_mode:
            with _sd_capture(out, target, image) as capture:
                fota_lab.run_sd_case(capture, fota_lab.STREAM_CASES[0], trial, power_cycle=False)
            out.status("PASS", "LAB", "512 bytes written and read back with zero mismatches")
            return
        with _sd_capture(out, target, image) as capture:
            if mode in diagnostics:
                for command in diagnostics[mode]:
                    fota_lab.sd_command(capture, command)
                return
            lines = fota_lab.sd_command(capture, "f")
            if mode in {"probe", stream_mode}:
                plan = fota_lab.stream_plan(lines, image, trial)
                fota_hil.note(commands.terminal_emit, "lab-stream-plan", plan)
                out.status("INFO", "LAB", f"SD stream approval digest {fota_hil.digest(plan)}")
                if mode == stream_mode:
                    fota_lab.run_sd_stream(capture, approval, plan)
            else:
                plan = fota_lab.media_plan(lines, image)
                fota_hil.note(commands.terminal_emit, "lab-media-plan", plan)
                out.status("INFO", "LAB", f"SD write approval digest {fota_hil.digest(plan)}")
                length = fota_lab.run_sd_write(capture, approval, plan)
                out.status("PASS", "LAB", f"{length} bytes verified after reset")
        if mode == stream_mode:
            out.status("PASS", "LAB", "all five files matched after peripheral cycling")
    except (OSError, ValueError) as exc:
        out.status("BLOCK", "LAB", str(exc))
        raise typer.Exit(EXIT_BLOCKED) from exc
