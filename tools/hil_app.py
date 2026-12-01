"""Typer commands of the hardware-in-the-loop bench; every result streams to the terminal."""

import json
import os
from argparse import Namespace
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import asdict
from functools import partial
from datetime import UTC, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Annotated

import typer
from rich.console import Console

from tools import fota_card, fota_doctor, fota_hil, fota_lab, mailbox_hil
from tools.adapters import board_discovery, commands, sd_link
from tools.adapters.avrdude import read_identity
from tools.adapters.capture import Capture
from tools.adapters.updi_mailbox import TransportFailure, open_mailbox
from tools.contract.loader import load_contract
from tools.device_detection.evidence import DeviceRole
from tools.device_detection.firmware_events import CapturedLine, StreamKind
from tools.device_detection.hardware_registry import EnrolledDevice, load_hardware_registry
from tools.fota_backup import BACKUP_ROOT
from tools.fota_backup import take as take_backup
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
EXIT_INTERRUPTED = 130
Approval = Annotated[str | None, typer.Option("--approval", help="Approved plan digest.")]
BackupRoot = Annotated[Path, typer.Option("--backup-root", help="Verified backup directory.")]
Provisioned = Annotated[
    bool,
    typer.Option("--provisioned", help="The Receiver already carries its provisioned BOOTSIZE."),
]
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
    found = board_discovery.live()
    ports = found.ports
    return default_capabilities(
        uart_access=all(role in ports and _accessible(ports[role]) for role in registry)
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
    held = board_discovery.check_port_owners(commands.terminal_emit)
    found = board_discovery.live()
    ports = found.ports
    by_path = {port: fota_doctor.PROGRAMMER_ROLE[role] for role, port in ports.items()}
    checks.extend(
        fota_doctor.adapter_checks(
            registry, ports, _accessible, lambda path: by_path[path] not in held, found.reasons
        )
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


@hil_app.command("mailbox")
def mailbox(
    phase: Annotated[
        str, typer.Option("--phase", help="A (pre-key), B (key) or C (key + RF).")
    ] = "A",
    image: Annotated[
        Path | None, typer.Option("--image", help="Receiver .hex for B and C.")
    ] = None,
    version: Annotated[int, typer.Option("--version", help="Firmware version of --image.")] = 2,
    stress: Annotated[
        bool, typer.Option("--stress", help="Add stress, soak and reset cycles.")
    ] = False,
    resets: Annotated[int, typer.Option("--resets", help="Only N reset-and-recovery cycles.")] = 0,
) -> None:
    """Run the Mailbox requirement checks on the enrolled Gateway (SRAM and UPDI reset only)."""
    out = _renderer("mailbox")
    gateway = load_hardware_registry()[DeviceRole.GATEWAY]
    try:
        staged = None
        if image is not None:
            staged = mailbox_hil.load_image(image, version)
        port = open_mailbox(board_discovery.port_for(DeviceRole.GATEWAY))
        report = mailbox_hil.run_phase(
            port,
            phase,
            serial=gateway.serial_number.hex(),
            evidence=ROOT / "hardware/evidence/mailbox",
            emit=lambda line: out.status("INFO", "MBX", line),
            image=staged,
            stress=(partial(mailbox_hil.stress_resets, n=resets),)
            if resets
            else (mailbox_hil.STRESS if stress else ()),
        )
    except (OSError, TransportFailure, PermissionError, ValueError) as exc:
        out.status("BLOCK", "MBX", str(exc))
        raise typer.Exit(EXIT_BLOCKED) from exc
    counts = report.counts()
    out.status("INFO", "MBX", " ".join(f"{k}={v}" for k, v in counts.items()))
    raise typer.Exit(1 if counts["FAIL"] else 0)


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
    held = board_discovery.check_port_owners(commands.terminal_emit)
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


def run_plan(chosen: tuple[Scenario, ...]) -> dict[str, object]:
    """Describe what a run approval covers: bench evidence or the full FOTA campaign."""
    ids = tuple(item.id for item in chosen)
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
    held = board_discovery.check_port_owners(commands.terminal_emit)
    if held:
        out.status("BLOCK", "HIL", f"adapter already owned: {', '.join(held)}")
        raise typer.Exit(EXIT_BLOCKED)
    capture = Capture(board_discovery.enrolled_ports(), sink_for(out))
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
    key_file: Annotated[Path | None, typer.Option("--key-file")] = None,
    apply: Annotated[bool, typer.Option("--apply", help="Write after approval.")] = False,
    approval: Approval = None,
    reprovision: Annotated[
        bool,
        typer.Option(
            "--reprovision",
            help="Factory-reset a provisioned Receiver; the digest covers its old journal.",
        ),
    ] = False,
) -> None:
    """Prepare (default) or apply the approved Receiver provisioning."""
    args = Namespace(
        mode="provision" if apply else "prepare-provision",
        bench_ready=True,
        approval=approval,
        key_file=key_file,
        led_capture=None,
        reprovision=reprovision,
    )
    status, reason = fota_hil.execute(commands.terminal_emit, args)
    typer.echo(f"{status} {reason}")
    raise typer.Exit(0 if status == fota_doctor.Verdict.PASSED else EXIT_BLOCKED)


@hil_app.command("sd-inspect")
def sd_inspect() -> None:
    """Read-only: validate the Receiver's SD layout through the MCU's own SD driver."""
    out = _renderer("sd-inspect")
    try:
        for level, text in fota_hil.inspect_board_sd():
            out.status(level, "SD", text)
    except (OSError, ValueError) as exc:
        out.status("BLOCK", "SD", str(exc))
        raise typer.Exit(EXIT_BLOCKED) from exc


@hil_app.command("sd-prepare")
def sd_prepare(
    apply: Annotated[bool, typer.Option("--apply", help="Write after approval.")] = False,
    approval: Approval = None,
) -> None:
    """Back up, then (with the digest) rewrite the card's MBR and FAT32 metadata on the MCU."""
    out = _renderer("sd-prepare")
    serial = load_hardware_registry()[DeviceRole.TRACKER].serial_number.hex()
    folder = ROOT / "artifacts/sd-media" / serial

    def emit(text: str) -> None:
        out.status("INFO", "SD", text)

    try:
        with sd_link.open_card(board_discovery.port_for(DeviceRole.TRACKER)) as card:
            if apply:
                fota_card.apply(card, approval, folder, emit)
                out.status("PASS", "SD", "canonical MBR, FAT32 and GOLDEN.HDR verified on the card")
                return
            image = folder / "canonical.img"
            folder.mkdir(parents=True, exist_ok=True)
            fota_card.canonical_image(image)
            plan = fota_card.prepare(card, serial, image, folder, emit)
    except (OSError, ValueError, PermissionError) as exc:
        out.status("BLOCK", "SD", str(exc))
        raise typer.Exit(EXIT_BLOCKED) from exc
    out.status("INFO", "SD", f"old sectors saved to {folder / plan['backup']}")
    out.status("INFO", "SD", f"Approval digest {fota_card.plan_digest(plan)}")
    raise typer.Exit(EXIT_BLOCKED)


@hil_app.command("provision-gateway")
def provision_gateway(
    key_file: Annotated[Path, typer.Option("--key-file")],
    apply: Annotated[bool, typer.Option("--apply", help="Write after approval.")] = False,
    approval: Approval = None,
) -> None:
    """Prepare (default) or apply the Gateway-only USERROW key write."""
    args = Namespace(
        mode="provision" if apply else fota_hil.PREPARE_PROVISION,
        approval=approval,
        key_file=key_file,
    )
    try:
        fota_hil.provision_gateway(commands.terminal_emit, args)
    except (OSError, ValueError, PermissionError) as exc:
        typer.echo(f"BLOCKED {exc}")
        raise typer.Exit(EXIT_BLOCKED) from exc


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
    checks = _static_checks()
    _report(out, checks)
    if any(check.status != fota_doctor.Verdict.PASSED for check in checks):
        raise typer.Exit(fota_doctor.exit_code(checks) or EXIT_BLOCKED)
    bench = fota_doctor.Bench(load_hardware_registry(), load_contract(ROOT), _images())
    probed = fota_doctor.read_bench(commands.terminal_emit, bench)
    _report(out, probed)
    owners = board_discovery.check_port_owners(commands.terminal_emit)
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
    held = board_discovery.check_port_owners(commands.terminal_emit)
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


@hil_app.command("flash-gateway")
def flash_gateway(
    approval: Approval = None,
) -> None:
    """Flash the enrolled Gateway with a built Sender image, page-scoped and digest-gated."""
    out = _renderer("flash-gateway")
    serial = load_hardware_registry()[DeviceRole.GATEWAY].serial_number
    try:
        manifest, _ = fota_hil.verified_artifacts()
        row = manifest["sender"]
    except (OSError, ValueError, KeyError) as exc:
        out.status("BLOCK", "FLASH", f"no verified Sender build: {exc}")
        raise typer.Exit(EXIT_BLOCKED) from exc
    plan = fota_hil.gateway_flash_plan(row, serial)
    if approval is None:
        out.status("INFO", "FLASH", f"Approval digest {fota_hil.digest(plan)}")
        raise typer.Exit(EXIT_BLOCKED)
    held = board_discovery.check_port_owners(commands.terminal_emit)
    if held:
        out.status("BLOCK", "FLASH", f"adapter already owned: {', '.join(held)}")
        raise typer.Exit(EXIT_BLOCKED)
    try:
        fota_hil.flash_gateway(commands.terminal_emit, row, serial, approval)
    except (OSError, ValueError, PermissionError) as exc:
        out.status("FAIL", "FLASH", str(exc))
        raise typer.Exit(1) from exc
    out.status("PASS", "FLASH", "Gateway sender written and read back")


@hil_app.command("lab-flash")
def lab_flash(
    approval: Approval = None,
    backup_root: BackupRoot = BACKUP_ROOT,
    provisioned: Provisioned = False,
) -> None:
    """Write the lab SD probe image to the Receiver after approval."""
    out = _renderer("lab-flash")
    try:
        plan = fota_lab.lab_plan(root=backup_root, provisioned=provisioned)
    except (OSError, ValueError) as exc:
        out.status("BLOCK", "LAB", f"cannot prepare original Receiver image or backup: {exc}")
        raise typer.Exit(EXIT_BLOCKED) from exc
    fota_hil.note(commands.terminal_emit, "lab-plan", dict(plan))
    if approval is None:
        out.status("INFO", "LAB", f"Approval digest {fota_hil.digest(dict(plan))}")
        raise typer.Exit(EXIT_BLOCKED)
    try:
        fota_lab.flash_lab(
            commands.terminal_emit, approval, root=backup_root, provisioned=provisioned
        )
    except PermissionError as exc:
        out.status("BLOCK", "LAB", str(exc))
        raise typer.Exit(EXIT_BLOCKED) from exc
    except (OSError, ValueError) as exc:
        out.status("FAIL", "LAB", str(exc))
        raise typer.Exit(1) from exc
    out.status("PASS", "LAB", "lab image written and read back; protected memory unchanged")


@hil_app.command("lab-backup")
def lab_backup(backup_root: BackupRoot = BACKUP_ROOT, provisioned: Provisioned = False) -> None:
    """Verify the original Receiver and privately back up its memory without board writes."""
    out = _renderer("lab-backup")
    try:
        target = fota_lab.original_receiver(provisioned=provisioned)
        hashes = fota_lab.backup_original(
            commands.terminal_emit, target, backup_root, provisioned=provisioned
        )
    except (OSError, ValueError) as exc:
        out.status("BLOCK", "LAB", str(exc))
        raise typer.Exit(EXIT_BLOCKED) from exc
    boot = load_contract(ROOT).fuses.bootsize_offset
    out.status("PASS", "LAB", f"{target.serial_number.hex()} BOOTSIZE={target.fuses[boot]:#04x}")
    for name, value in hashes.items():
        out.status("PASS", "BACKUP", f"{name} sha256 {value}")


@contextmanager
def _sd_capture(out: Renderer, target: fota_hil.LabTarget, image: str) -> Iterator[Capture]:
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


BUS_MODE = "bus"
SD_APP_LINE = "SD_APP"


@hil_app.command("lab-sd")
def lab_sd(
    mode: Annotated[str, typer.Argument()] = "check",
    repeat: Annotated[int, typer.Option("--repeat", help="Bus mode: attempts in one session.")] = 1,
    idle: Annotated[float, typer.Option("--idle", help="Bus mode: idle seconds mid-run.")] = 0.0,
) -> None:
    """Write and verify a.bin, b.bin and a 100 KiB ASCII file (check), or run the bus gate (bus)."""
    out = _renderer("lab-sd", Level.TRACE)
    if mode not in {"check", BUS_MODE}:
        msg = f"unknown SD lab mode: {mode}"
        raise typer.BadParameter(msg)
    try:
        target = fota_lab.original_receiver()
        image = fota_lab.verify_installed(commands.terminal_emit, target)
        with _sd_capture(out, target, image) as capture:
            if mode == BUS_MODE:
                for attempt in range(repeat):
                    if idle and attempt == repeat // 2:
                        out.status("INFO", "LAB", f"idle {idle:.0f} s before attempt {attempt + 1}")
                        capture.wait(lambda: False, idle)
                    lines = fota_lab.sd_command(capture, "S")
                    result = next((x for x in lines if SD_APP_LINE in x), "no SD_APP line")
                    out.status("INFO", "LAB", f"attempt {attempt + 1}/{repeat}: {result}")
                return
            report = fota_lab.check_files(capture)
        for item in report["files"]:
            out.status(
                "INFO", "LAB", f"{item['file']} {item['bytes']} bytes sha256 {item['sha256']}"
            )
        for line in report["files"][0]["text"].splitlines()[:4]:
            out.status("INFO", "LAB", f"a.bin: {line}")
        out.status(
            "PASS",
            "LAB",
            f"files verified {report['files_verified']}/3, written {report['bytes_written']}, "
            f"read {report['bytes_read']}, mismatches {report['mismatches']}",
        )
    except (OSError, ValueError) as exc:
        out.status("BLOCK", "LAB", str(exc))
        raise typer.Exit(EXIT_BLOCKED) from exc
