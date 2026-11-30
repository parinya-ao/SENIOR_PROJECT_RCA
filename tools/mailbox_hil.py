"""Mailbox HIL requirements (MBX-xx): one check per requirement, run through a MailboxPort."""

import binascii
import itertools
import json
import secrets
import statistics
import time
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Literal

from tools.adapters.commands import ROOT
from tools.adapters.updi_mailbox import MailboxPort, Recovery, TransportFailure, UpdiMailbox
from tools.contract.loader import load_contract
from tools.firmware.domain import FirmwareFormat, FirmwareMetadata
from tools.firmware.service import contract_mcu, validate_receiver

PREFIX = "[GATEWAY] UART1 "
OFF_MAGIC, OFF_MODE, OFF_RX_FULL, OFF_TX_FULL, OFF_TX_LEN, OFF_RX_LEN, OFF_RX, OFF_TX = (
    0, 1, 2, 3, 4, 5, 6, 261,
)  # fmt: skip
MAGIC = 0xB1
TX_BYTES = 128
REPLY_SECONDS = 2.0
SILENCE_SECONDS = 0.4
RUN_ZERO_SECONDS = 1.5
OUTPUT_WAIT_SECONDS = 2.0
POLL_SECONDS = 0.002
OVERSIZE_FRAME = 600
CLEAR = b"\x00"
KIND_BLOCK = "block"
NOT_CONSUMED = "did not consume"
BLOCKED_LABEL = "BLOCKED"
BUSY_PROBE_SECONDS = 6.0
SPACE = " "
GET_FIELDS = 4
BUSY_FIELDS = 3
KIND_RECOVERY = "recovery"
PHASE_A = "A"
FAULT_CRC, FAULT_SEQ, FAULT_SILENT = "crc", "seq", "silent"
OP_GET, OP_ERROR, STATE_BUSY = "GET", "ERROR", "BUSY"
STATE_PENDING, STATE_READY = "PENDING", "READY"
READY_STATES = ("READY", "PENDING")
INVALID_IMAGE = ["ERROR", "sealing", "invalid-image"]
Source = Literal["hardware", "host-model", "blocked"]


class Verdict(StrEnum):
    """Result of one requirement."""

    PASS = "PASS"  # noqa: S105
    FAIL = "FAIL"
    BLOCKED = "BLOCKED"
    NOT_APPLICABLE = "N/A"


@dataclass(frozen=True)
class Outcome:
    """What one check observed."""

    id: str
    verdict: Verdict
    source: Source
    detail: str
    metrics: dict[str, float] = field(default_factory=dict)


@dataclass(frozen=True)
class Requirement:
    """One catalogued mailbox requirement; ``check`` is None when it is not hardware-testable."""

    id: str
    text: str
    phase: Literal["A", "B", "C"] | None
    check: Callable[[Bench], Outcome] | None = None
    reason: str | None = None


def percentiles(samples: list[float]) -> dict[str, float]:
    """Return p50/p95/p99/max/n using inclusive quantiles."""
    if len(samples) < 2:  # noqa: PLR2004
        value = samples[0] if samples else 0.0
        return {"p50": value, "p95": value, "p99": value, "max": value, "n": float(len(samples))}
    cuts = statistics.quantiles(samples, n=100, method="inclusive")
    return {
        "p50": statistics.median(samples),
        "p95": cuts[94],
        "p99": cuts[98],
        "max": max(samples),
        "n": float(len(samples)),
    }


@dataclass(frozen=True)
class Image:
    """The Receiver image the Gateway is asked to stage; only its bytes and version are used."""

    payload: bytes
    version: int

    @property
    def crc(self) -> int:
        """Whole-image CRC-32 as the firmware computes it."""
        return binascii.crc32(self.payload) & 0xFFFFFFFF

    def start(self, run: str, op: str = "S", *, crc: int | None = None) -> str:
        """Return the `@S`/`@R` frame for this image."""
        crc = self.crc if crc is None else crc
        return f"@{op} {run} {len(self.payload):08X} {self.version:08X} {crc:08X}"


def load_image(path: Path, version: int) -> Image:
    """Validate a Receiver .hex against the contract and return its transferable payload."""
    contract = load_contract(ROOT)
    metadata = FirmwareMetadata(version, FirmwareFormat.HEX, contract_mcu(contract) or "")
    return Image(validate_receiver(path, metadata, contract).image.payload, version)


class Bench:
    """One Gateway session: framing, run-ID filtering, transcript and time scaling."""

    def __init__(
        self, port: MailboxPort, serial: str, *, scale: float = 1.0, image: Image | None = None
    ) -> None:
        """Bind a port; ``scale`` shrinks every wait for host-model runs."""
        self.image = image
        self.port = port
        self.serial = serial.upper()
        self.scale = scale
        self.transcript: list[str] = []
        self.raw: list[bytes] = []
        self.discarded: list[str] = []

    @property
    def source(self) -> Source:
        """Evidence label: hardware only for the real UPDI port."""
        return "hardware" if isinstance(self.port, UpdiMailbox) else "host-model"

    def log(self, text: str) -> None:
        """Append a timestamped transcript line."""
        self.transcript.append(f"{time.monotonic():.3f} {text}")

    def sleep(self, seconds: float) -> None:
        """Wait ``seconds`` (scaled)."""
        time.sleep(seconds * self.scale)

    def new_run(self) -> str:
        """Return a fresh uppercase 8-digit run ID (never zero)."""
        return f"{secrets.randbelow(0xFFFFFFFE) + 1:08X}"

    def send(self, line: str, timeout: float = 5.0) -> None:
        """Deliver one newline-terminated frame."""
        self.log(f"TX {line!r}")
        self.port.put(line.encode("latin-1") + b"\n", timeout * max(self.scale, 0.2))

    def expect(self, run: str, seconds: float = REPLY_SECONDS) -> list[str] | None:
        """Return the fields of the next line for ``run``; other runs' lines are discarded."""
        deadline = time.monotonic() + seconds * self.scale
        while True:
            raw = self.port.get()
            if raw:
                self.raw.append(raw)
                text = raw.decode("latin-1").rstrip("\n")
                self.log(f"RX {text!r}")
                if text.startswith(PREFIX):
                    line_run, _, message = text[len(PREFIX) :].partition(" ")
                    if line_run == run:
                        return message.split()
                self.discarded.append(text)
            elif time.monotonic() >= deadline:
                return None
            else:
                time.sleep(POLL_SECONDS * self.scale)

    def handshake(self, run: str | None = None) -> tuple[str, list[str], float]:
        """Send ``@H`` and return (run, reply fields, latency ms); fields are empty on silence."""
        run = run or self.new_run()
        started = time.monotonic()
        self.send(f"@H {run}")
        fields = self.expect(run) or []
        return run, fields, (time.monotonic() - started) * 1000.0

    def serve(
        self, run: str, image: Image, *, fault: str | None = None, seconds: float = 150.0
    ) -> list[tuple[float, list[str]]]:
        """Answer the Gateway's GET requests for ``run`` until an ERROR/VERIFIED line or timeout.

        ``fault`` is None (good data), "crc" (bad chunk CRC), "seq" (wrong sequence) or "silent".
        """
        seen: list[tuple[float, list[str]]] = []
        deadline = time.monotonic() + seconds * self.scale
        while time.monotonic() < deadline:
            fields = self.expect(run, 0.5)
            if fields is None:
                continue
            seen.append((time.monotonic(), fields))
            if fields[0] == OP_GET and len(fields) == GET_FIELDS and fault != FAULT_SILENT:
                seq, offset, length = (int(value, 16) for value in fields[1:])
                data = image.payload[offset : offset + length]
                crc = binascii.crc32(data) ^ (1 if fault == FAULT_CRC else 0)
                seq += 1 if fault == FAULT_SEQ else 0
                self.send(f"@D {run} {seq:08X} {crc & 0xFFFFFFFF:08X} {data.hex().upper()}")
            elif fields[0] in ("ERROR", "VERIFIED", "HISTORICAL"):
                break
        return seen

    def silent(self, line: str, seconds: float = SILENCE_SECONDS) -> bool:
        """True when ``line`` draws no reply for its own run ID within ``seconds``."""
        run = line.split(" ")[1] if SPACE in line else ""
        self.send(line)
        return self.expect(run, seconds) is None

    def serves(self) -> bool:
        """True when a fresh handshake is answered with the enrolled serial."""
        _, fields, _ = self.handshake()
        return len(fields) == 3 and fields[1] == self.serial  # noqa: PLR2004


def _out(bench: Bench, ident: str, passed: bool, detail: str, **metrics: float) -> Outcome:
    return Outcome(
        ident, Verdict.PASS if passed else Verdict.FAIL, bench.source, detail, dict(metrics)
    )


def mbx01_probe(bench: Bench) -> Outcome:
    """Magic byte is present at the published mailbox base."""
    magic = bench.port.peek(OFF_MAGIC, 1)
    return _out(bench, "MBX-01", magic == bytes([MAGIC]), f"magic={magic.hex()}")


def mbx02_legacy_path(bench: Bench) -> Outcome:
    """With block mode off the legacy single-byte path still answers; block mode is restored."""
    run = bench.new_run()
    bench.port.set_block(on=False)
    try:
        bench.port.legacy_send(f"@H {run}\n".encode())
        reply = bench.port.legacy_recv(REPLY_SECONDS * bench.scale)
    finally:
        bench.port.set_block(on=True)
    ok = f"{PREFIX}{run} READY {bench.serial}".encode() in reply
    return _out(bench, "MBX-02", ok and bench.serves(), f"legacy_reply={len(reply)}B")


def mbx03_consume(bench: Bench) -> Outcome:
    """A delivered block is consumed (rx_full cleared) and produces the reply."""
    run = bench.new_run()
    started = time.monotonic()
    bench.send(f"@H {run}")
    consumed_ms = -1.0
    deadline = started + REPLY_SECONDS * bench.scale
    while time.monotonic() < deadline:
        if bench.port.peek(OFF_RX_FULL, 1) == CLEAR:
            consumed_ms = (time.monotonic() - started) * 1000.0
            break
    fields = bench.expect(run)
    return _out(
        bench, "MBX-03", consumed_ms >= 0 and fields is not None,
        f"consume_ms={consumed_ms:.1f}", consume_ms=consumed_ms,
    )  # fmt: skip


def mbx04_empty_block(bench: Bench) -> Outcome:
    """rx_full=1 with rx_len=0 is released without data and the firmware keeps serving."""
    bench.port.poke(OFF_RX_LEN, 0)
    bench.port.poke(OFF_RX_FULL, 1)
    released = False
    deadline = time.monotonic() + REPLY_SECONDS * bench.scale
    while time.monotonic() < deadline and not released:
        released = bench.port.peek(OFF_RX_FULL, 1) == CLEAR
    return _out(bench, "MBX-04", released and bench.serves(), f"released={released}")


def mbx05_split_payload(bench: Bench) -> Outcome:
    """A 300-byte junk line is split across two blocks and does not break the parser."""
    bench.send("x" * 299)
    return _out(bench, "MBX-05", bench.serves(), "300B split then handshake")


def mbx06_line_shape(bench: Bench) -> Outcome:
    """Firmware lines end with a newline and fit 1..128 bytes."""
    bench.raw.clear()
    _, fields, _ = bench.handshake()
    raw = bench.raw[-1] if bench.raw else b""
    ok = bool(fields) and raw.endswith(b"\n") and 1 <= len(raw) <= TX_BYTES
    return _out(bench, "MBX-06", ok, f"tx_len={len(raw)}")


def mbx07_backpressure(bench: Bench) -> Outcome:
    """An uncollected line makes the next reply wait then drop; nothing partial or stale follows."""
    first, second = bench.new_run(), bench.new_run()
    bench.send(f"@H {first}")
    bench.sleep(0.3)
    bench.send(f"@H {second}")
    bench.sleep(OUTPUT_WAIT_SECONDS + 0.6)
    kept = bench.expect(first, 0.2)
    late = bench.expect(second, 0.5)
    return _out(
        bench, "MBX-07", kept is not None and late is None and bench.serves(),
        f"first_kept={kept is not None} second_dropped={late is None}",
    )  # fmt: skip


def mbx08_rx_stall(bench: Bench) -> Outcome:
    """While firmware waits on a full tx, a second put times out with a typed block failure."""
    runs = [bench.new_run() for _ in range(2)]
    bench.send(f"@H {runs[0]}")
    bench.sleep(0.3)
    bench.send(f"@H {runs[1]}")
    bench.send(f"@H {bench.new_run()}")
    refused = False
    try:
        bench.port.put(b"@H " + bench.new_run().encode() + b"\n", 0.5 * max(bench.scale, 0.2))
    except TransportFailure as failure:
        refused = failure.kind == KIND_BLOCK and NOT_CONSUMED in str(failure)
    bench.sleep(OUTPUT_WAIT_SECONDS + 0.6)
    bench.port.get()  # free tx so the stalled firmware can finish
    bench.sleep(OUTPUT_WAIT_SECONDS + 0.6)
    while bench.port.get():
        pass
    return _out(bench, "MBX-08", refused and bench.serves(), f"put_refused={refused}")


def _reset_cycle(bench: Bench) -> tuple[Recovery | None, bool, str]:
    """One canonical reset, then a handshake; a recovery failure is data, any other error raises."""
    try:
        recovery = bench.port.reset()
    except TransportFailure as failure:
        if failure.kind != KIND_RECOVERY:
            raise
        return None, False, str(failure)
    return recovery, bench.serves(), ""


def mbx09_reset(bench: Bench) -> Outcome:
    """A reset halts the core (OCD stop-on-reset); the canonical reset resumes it and times it."""
    recovery, served, error = _reset_cycle(bench)
    if recovery is None:
        return _out(bench, "MBX-09", False, error)
    detail = f"halted={recovery.halted} recovery_ms={recovery.operational_ms:.0f}"
    return _out(
        bench, "MBX-09", served, detail,
        recovery_ms=recovery.operational_ms, resume_ms=recovery.resume_ms,
    )  # fmt: skip


def mbx10_stale_session(bench: Bench) -> Outcome:
    """A stale tx line and a half-delivered rx block from a dead host do not disturb a new run."""
    stale = f"{PREFIX}DEADBEEF READY {bench.serial} BLOCKED\n".encode()
    for index, byte in enumerate(stale):
        bench.port.poke(OFF_TX + index, byte)
    bench.port.poke(OFF_TX_LEN, len(stale))
    bench.port.poke(OFF_TX_FULL, 1)
    for index, byte in enumerate(b"xx\n"):
        bench.port.poke(OFF_RX + index, byte)
    bench.port.poke(OFF_RX_LEN, 3)
    bench.port.poke(OFF_RX_FULL, 1)
    bench.port.reattach()
    run, fields, _ = bench.handshake()
    ok = len(fields) == 3 and run != "DEADBEEF"  # noqa: PLR2004
    return _out(bench, "MBX-10", ok, f"stale_discarded={len(bench.discarded)}")


def mbx20_handshake(bench: Bench) -> Outcome:
    """READY reply carries the enrolled AVR serial and a readiness label."""
    _, fields, latency = bench.handshake()
    ok = len(fields) == 3 and fields[0] == "READY" and fields[1] == bench.serial  # noqa: PLR2004
    return _out(bench, "MBX-20", ok, f"fields={fields}", latency_ms=latency)


def mbx21_run_zero(bench: Bench) -> Outcome:
    """Run ID 0 is ignored."""
    quiet = bench.silent("@H 00000000", RUN_ZERO_SECONDS)
    return _out(bench, "MBX-21", quiet and bench.serves(), f"silent={quiet}")


def mbx22_malformed(bench: Bench) -> Outcome:
    """Malformed frames draw no reply and the parser recovers."""
    run = "0000ABCD"
    frames = [
        f"@X {run}",
        f"@H {run.lower()}",
        "@H 0000ABC",
        f"@H {run} 00000001",
        f"H {run}",
        f"@H {run}\x01",
        "@H " + "A" * OVERSIZE_FRAME,
    ]
    loud = [frame[:20] for frame in frames if not bench.silent(frame)]
    return _out(bench, "MBX-22", not loud and bench.serves(), f"answered={loud}")


def mbx23_resync(bench: Bench) -> Outcome:
    """A new '@' mid-frame resynchronizes the parser."""
    run = bench.new_run()
    bench.send(f"garbage@H {run}")
    fields = bench.expect(run)
    return _out(bench, "MBX-23", fields is not None, f"fields={fields}")


def mbx24_not_ready(bench: Bench) -> Outcome:
    """S and R are ignored while the Gateway is not ready."""
    run, fields, _ = bench.handshake()
    state = fields[2] if len(fields) == 3 else "?"  # noqa: PLR2004
    quiet = bench.silent(f"@S {run} 00000010 00000002 00000000", 1.0) and bench.silent(
        f"@R {run} 00000010 00000002 00000000", 1.0
    )
    return _out(bench, "MBX-24", state == BLOCKED_LABEL and quiet, f"state={state} silent={quiet}")


def _ready(bench: Bench) -> tuple[str, str]:
    """Return a fresh handshake run and its readiness label."""
    run, fields, _ = bench.handshake()
    return run, fields[2] if len(fields) == 3 else "?"  # noqa: PLR2004


def _need_image(bench: Bench, ident: str) -> Image | Outcome:
    if bench.image is None:
        return Outcome(ident, Verdict.BLOCKED, "blocked", "no --image given")
    return bench.image


def mbx25_ready_after_key(bench: Bench) -> Outcome:
    """With the key provisioned the handshake reports READY (or PENDING for a pending install)."""
    _, state = _ready(bench)
    return _out(bench, "MBX-25", state in READY_STATES, f"state={state}")


def mbx26_single_use(bench: Bench) -> Outcome:
    """S needs a fresh handshake: none, a superseded run, and a reused run are all ignored."""
    image = _need_image(bench, "MBX-26")
    if isinstance(image, Outcome):
        return image
    stranger = bench.silent(image.start(bench.new_run()), 1.0)
    old, _ = _ready(bench)
    _ready(bench)  # supersedes ``old``
    superseded = bench.silent(image.start(old), 1.0)
    run, _ = _ready(bench)
    bench.send(f"@S {run} 00000000 {image.version:08X} 00000000")
    first = bench.expect(run)
    reused = bench.silent(f"@S {run} 00000000 {image.version:08X} 00000000", 1.0)
    ok = stranger and superseded and first is not None and reused
    return _out(bench, "MBX-26", ok, f"stranger={stranger} superseded={superseded} reused={reused}")


def mbx27_invalid_image(bench: Bench) -> Outcome:
    """Size 0, oversize and version 0 are refused with `ERROR sealing invalid-image`."""
    image = _need_image(bench, "MBX-27")
    if isinstance(image, Outcome):
        return image
    cases = {
        "size0": f"00000000 {image.version:08X} 00000000",
        "oversize": f"FFFFFFFF {image.version:08X} 00000000",
        "version0": f"{len(image.payload):08X} 00000000 {image.crc:08X}",
    }
    bad = []
    for name, tail in cases.items():
        run, _ = _ready(bench)
        bench.send(f"@S {run} {tail}")
        reply = bench.expect(run)
        if reply is None or reply[:3] != INVALID_IMAGE:
            bad.append(f"{name}={reply}")
    return _out(bench, "MBX-27", not bad, f"mismatches={bad}")


def mbx28_chunk_failure(bench: Bench) -> Outcome:
    """Bad chunk CRC, wrong sequence or silence end in `ERROR sealing uart-chunk-failed`."""
    image = _need_image(bench, "MBX-28")
    if isinstance(image, Outcome):
        return image
    bad = []
    for fault in (FAULT_CRC, FAULT_SEQ, FAULT_SILENT):
        run, _ = _ready(bench)
        bench.send(image.start(run))
        seen = bench.serve(run, image, fault=fault, seconds=60.0)
        last = seen[-1][1] if seen else []
        if last[:3] != ["ERROR", "sealing", "uart-chunk-failed"]:
            bad.append(f"{fault}={last}")
    return _out(bench, "MBX-28", not bad, f"mismatches={bad}")


def mbx29_crc_mismatch(bench: Bench) -> Outcome:
    """Good chunks but a wrong declared whole-image CRC end in `ERROR sealing invalid-image`."""
    image = _need_image(bench, "MBX-29")
    if isinstance(image, Outcome):
        return image
    run, _ = _ready(bench)
    bench.send(image.start(run, crc=image.crc ^ 1))
    seen = bench.serve(run, image, seconds=300.0)
    last = seen[-1][1] if seen else []
    return _out(bench, "MBX-29", last[:3] == INVALID_IMAGE, f"last={last}")


def mbx30_recover_no_match(bench: Bench) -> Outcome:
    """R with no matching journal entry is refused with `ERROR journal no-matching-install`."""
    image = _need_image(bench, "MBX-30")
    if isinstance(image, Outcome):
        return image
    run, _ = _ready(bench)
    bench.send(image.start(run, "R"))
    reply = bench.expect(run)
    ok = reply is not None and reply[:3] == ["ERROR", "journal", "no-matching-install"]
    return _out(bench, "MBX-30", ok, f"reply={reply}")


def _staged(bench: Bench, image: Image) -> tuple[str, list[tuple[float, list[str]]]]:
    """Start a transfer and serve it until the first STAGE/ERROR after sealing."""
    run, _ = _ready(bench)
    bench.send(image.start(run))
    seen: list[tuple[float, list[str]]] = []
    deadline = time.monotonic() + 300.0 * bench.scale
    while time.monotonic() < deadline:
        seen += bench.serve(run, image, seconds=2.0)
        if any(f[:2] == ["STAGE", "starting"] or f[0] == OP_ERROR for _, f in seen):
            break
    return run, seen


def mbx31_start_no_receiver(bench: Bench) -> Outcome:
    """RF START with no Receiver: STAGE, HEARTBEATs, BUSY to a new handshake, then no-reply."""
    image = _need_image(bench, "MBX-31")
    if isinstance(image, Outcome):
        return image
    run, seen = _staged(bench, image)
    staged = next((t for t, f in seen if f[:2] == ["STAGE", "starting"]), None)
    if staged is None:
        return _out(bench, "MBX-31", False, f"no STAGE starting: {seen[-1:]}")
    busy_run = bench.new_run()
    sent_busy = False
    busy_state = ""
    last: list[str] = []
    beats = [staged]
    deadline = time.monotonic() + 40.0 * bench.scale
    while time.monotonic() < deadline and last[:1] != ["ERROR"]:
        if not sent_busy and time.monotonic() - staged > BUSY_PROBE_SECONDS * bench.scale:
            bench.send(f"@H {busy_run}")
            sent_busy = True
        for line_run in (run, busy_run):
            fields = bench.expect(line_run, 0.3)
            if fields and line_run == busy_run:
                busy_state = fields[2] if len(fields) == BUSY_FIELDS else ""
            elif fields:
                last = fields
                if fields == ["HEARTBEAT"]:
                    beats.append(time.monotonic())
    ended = time.monotonic()
    gaps = [b - a for a, b in itertools.pairwise(beats)]
    timeout_s = (ended - staged) / max(bench.scale, 1e-9)
    ok = last[:3] == ["ERROR", "start", "no-reply"] and busy_state == STATE_BUSY
    return _out(
        bench, "MBX-31", ok, f"last={last} heartbeats={len(gaps)}",
        start_timeout_s=timeout_s, heartbeat_gap_s=statistics.fmean(gaps) if gaps else 0.0,
    )  # fmt: skip


def mbx32_after_no_reply(bench: Bench) -> Outcome:
    """After the failed start the readiness label decides what S does next."""
    image = _need_image(bench, "MBX-32")
    if isinstance(image, Outcome):
        return image
    run, state = _ready(bench)
    if state == STATE_PENDING:
        bench.send(image.start(run))
        reply = bench.expect(run)
        ok = reply is not None and reply[:3] == ["ERROR", "journal", "pending-install"]
        return _out(bench, "MBX-32", ok, f"state=PENDING reply={reply}")
    _, seen = _staged(bench, image)
    ok = state == STATE_READY and any(f[:2] == ["STAGE", "starting"] for _, f in seen)
    return _out(bench, "MBX-32", ok, f"state={state} seen={[f for _, f in seen][-2:]}")


def mbx33_reset_mid_run(bench: Bench) -> Outcome:
    """A UPDI reset in the middle of a start restarts the firmware and a handshake answers."""
    image = _need_image(bench, "MBX-33")
    if isinstance(image, Outcome):
        return image
    _staged(bench, image)
    recovery, served, error = _reset_cycle(bench)
    if recovery is None:
        return _out(bench, "MBX-33", False, error)
    _, state = _ready(bench)
    return _out(
        bench, "MBX-33", served and state in READY_STATES, f"state={state}",
        recovery_ms=recovery.operational_ms,
    )  # fmt: skip


def _stats(  # noqa: PLR0913, PLR0917
    bench: Bench,
    ident: str,
    ok: int,
    total: int,
    latencies: list[float],
    detail: str,
    **extra: float,
) -> Outcome:
    metrics = {
        **percentiles(latencies),
        "ok": float(ok),
        "success_rate": ok / max(total, 1),
        **extra,
    }
    return _out(bench, ident, ok == total, f"{ok}/{total} {detail}", **metrics)


def stress_handshakes(bench: Bench, n: int = 1000) -> Outcome:
    """N sequential handshakes: success count and round-trip latency percentiles."""
    latencies, ok = [], 0
    for _ in range(n):
        _, fields, latency = bench.handshake()
        if len(fields) == BUSY_FIELDS and fields[1] == bench.serial:
            ok += 1
            latencies.append(latency)
    return _stats(bench, "STRESS-HS", ok, n, latencies, "handshakes")


def stress_junk_blocks(bench: Bench, n: int = 200) -> Outcome:
    """N full 255-byte junk blocks, each followed by a handshake."""
    latencies, ok = [], 0
    for _ in range(n):
        bench.send("x" * 254)
        _, fields, latency = bench.handshake()
        if len(fields) == BUSY_FIELDS:
            ok += 1
            latencies.append(latency)
    return _stats(bench, "STRESS-JUNK", ok, n, latencies, "junk+handshake")


def soak(bench: Bench, seconds: float = 600.0, period_s: float = 0.5) -> Outcome:
    """One handshake every ``period_s`` for ``seconds`` (scaled)."""
    latencies, ok, total = [], 0, 0
    end = time.monotonic() + seconds * bench.scale
    while time.monotonic() < end:
        tick = time.monotonic()
        _, fields, latency = bench.handshake()
        total += 1
        if len(fields) == BUSY_FIELDS:
            ok += 1
            latencies.append(latency)
        bench.sleep(max(0.0, period_s - (time.monotonic() - tick) / max(bench.scale, 1e-9)))
    return _stats(bench, "STRESS-SOAK", ok, total, latencies, f"over {seconds:.0f}s")


def stress_resets(bench: Bench, n: int = 100) -> Outcome:
    """N canonical reset cycles: latency percentiles, halts seen and unexpected failures."""
    times, ok, halted_seen = [], 0, 0
    for _ in range(n):
        recovery, served, _error = _reset_cycle(bench)
        if recovery is not None and served:
            ok += 1
            halted_seen += recovery.halted
            times.append(recovery.operational_ms)
    extra = {
        "halted_seen": float(halted_seen),
        "unexpected": float(n - ok),
        "recovery_mean_ms": statistics.fmean(times) if times else 0.0,
        "recovery_max_ms": max(times, default=0.0),
    }
    return _stats(bench, "STRESS-RESET", ok, n, times, "reset cycles", **extra)


def _stress_id(check: Callable[[Bench], Outcome]) -> str:
    """Upper-case name of a stress function, also when it is a functools.partial."""
    target = getattr(check, "func", check)
    return target.__name__.upper()


STRESS = (stress_handshakes, stress_junk_blocks, soak, stress_resets)


def _na(ident: str, text: str, reason: str) -> Requirement:
    return Requirement(ident, text, None, None, reason)


CATALOG: tuple[Requirement, ...] = (
    Requirement("MBX-01", "mailbox published, magic 0xB1", "A", mbx01_probe),
    Requirement("MBX-02", "legacy path answers with block mode off", "A", mbx02_legacy_path),
    Requirement("MBX-03", "host block consumed byte-exact", "A", mbx03_consume),
    Requirement("MBX-04", "empty rx block released", "A", mbx04_empty_block),
    Requirement("MBX-05", "payload over 255 B split", "A", mbx05_split_payload),
    Requirement("MBX-06", "firmware line shape 1..128 B newline", "A", mbx06_line_shape),
    Requirement("MBX-07", "tx backpressure drops cleanly", "A", mbx07_backpressure),
    Requirement("MBX-08", "rx stall gives typed put timeout", "A", mbx08_rx_stall),
    Requirement("MBX-09", "reset detected and recovered", "A", mbx09_reset),
    Requirement("MBX-10", "stale session does not break new run", "A", mbx10_stale_session),
    _na("MBX-11", "store readback mismatch retry", "host retry path; no hardware fault source"),
    _na("MBX-12", "firmware line over 127 chars truncated", "production lines are 111 B or less"),
    Requirement("MBX-20", "H reply with enrolled serial", "A", mbx20_handshake),
    Requirement("MBX-21", "run 0 ignored", "A", mbx21_run_zero),
    Requirement("MBX-22", "malformed frames ignored", "A", mbx22_malformed),
    Requirement("MBX-23", "@ resynchronizes", "A", mbx23_resync),
    Requirement("MBX-24", "S/R ignored when not ready", "A", mbx24_not_ready),
    Requirement("MBX-25", "READY after key", "B", mbx25_ready_after_key),
    Requirement("MBX-26", "S needs a fresh single-use handshake", "B", mbx26_single_use),
    Requirement("MBX-27", "invalid image refused", "B", mbx27_invalid_image),
    Requirement("MBX-28", "chunk failure ends sealing", "B", mbx28_chunk_failure),
    Requirement("MBX-29", "declared CRC mismatch refused", "B", mbx29_crc_mismatch),
    Requirement("MBX-30", "R without journal refused", "B", mbx30_recover_no_match),
    Requirement("MBX-31", "start with no Receiver", "C", mbx31_start_no_receiver),
    Requirement("MBX-32", "state after no-reply", "C", mbx32_after_no_reply),
    Requirement("MBX-33", "reset mid-run recovers", "C", mbx33_reset_mid_run),
    _na("MBX-34", "successful install path", "BLOCKED: needs a Receiver"),
)


@dataclass
class Report:
    """One phase run."""

    phase: str
    serial: str
    source: Source
    started: str
    ended: str = ""
    outcomes: list[Outcome] = field(default_factory=list)

    def counts(self) -> dict[str, int]:
        """Return verdict totals."""
        return {v.value: sum(o.verdict is v for o in self.outcomes) for v in Verdict}


def run_phase(  # noqa: PLR0913
    port: MailboxPort,
    phase: str,
    *,
    serial: str,
    evidence: Path,
    emit: Callable[[str], None],
    scale: float = 1.0,
    image: Image | None = None,
    stress: Sequence[Callable[[Bench], Outcome]] = (),
) -> Report:
    """Run every check of ``phase``; abort first if the answering board is not ``serial``."""
    bench = Bench(port, serial, scale=scale, image=image)
    report = Report(phase, bench.serial, bench.source, datetime.now(UTC).isoformat())
    _, fields, _ = bench.handshake()
    if len(fields) != 3 or fields[1] != bench.serial:  # noqa: PLR2004
        msg = f"handshake identity differs from enrollment: {fields}"
        raise PermissionError(msg)
    lost: str | None = None
    for row in CATALOG:
        if row.check is None:
            verdict = (
                Verdict.BLOCKED
                if (row.reason or "").startswith("BLOCKED")
                else Verdict.NOT_APPLICABLE
            )
            outcome = Outcome(
                row.id,
                verdict,
                "blocked" if verdict is Verdict.BLOCKED else bench.source,
                row.reason or "",
            )
        elif row.phase != phase:
            continue
        elif lost is not None:
            outcome = Outcome(row.id, Verdict.BLOCKED, "blocked", lost)
        else:
            try:
                outcome = row.check(bench)
            except (TransportFailure, OSError) as failure:
                lost = f"{getattr(failure, 'kind', 'os')}: {failure}"
                outcome = Outcome(row.id, Verdict.BLOCKED, "blocked", lost)
        report.outcomes.append(outcome)
        emit(f"{outcome.id} {outcome.verdict.value} {outcome.source} {outcome.detail}")
    for run_stress in stress if phase == PHASE_A and lost is None else ():
        try:
            outcome = run_stress(bench)
        except (TransportFailure, OSError) as failure:
            outcome = Outcome(_stress_id(run_stress), Verdict.BLOCKED, "blocked", str(failure))
            report.outcomes.append(outcome)
            emit(f"{outcome.id} BLOCKED {outcome.detail}")
            break
        report.outcomes.append(outcome)
        emit(f"{outcome.id} {outcome.verdict.value} {outcome.detail} {outcome.metrics}")
    report.ended = datetime.now(UTC).isoformat()
    evidence.mkdir(parents=True, exist_ok=True)
    stamp = report.started.replace(":", "").replace("+", "Z")[:19]
    body = {
        "phase": phase,
        "serial": report.serial,
        "source": report.source,
        "started": report.started,
        "ended": report.ended,
        "counts": report.counts(),
        "outcomes": [{**asdict(o), "verdict": o.verdict.value} for o in report.outcomes],
    }
    (evidence / f"{stamp}-phase{phase}.json").write_text(json.dumps(body, indent=2) + "\n")
    (evidence / f"{stamp}-phase{phase}.log").write_text("\n".join(bench.transcript) + "\n")
    return report
