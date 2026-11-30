"""Mailbox HIL requirements (MBX-xx): one check per requirement, run through a MailboxPort."""

import json
import secrets
import statistics
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Literal

from tools.adapters.updi_mailbox import MailboxPort, TransportFailure, UpdiMailbox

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
SPACE = " "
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


class Bench:
    """One Gateway session: framing, run-ID filtering, transcript and time scaling."""

    def __init__(self, port: MailboxPort, serial: str, *, scale: float = 1.0) -> None:
        """Bind a port; ``scale`` shrinks every wait for host-model runs."""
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

    def silent(self, line: str, seconds: float = SILENCE_SECONDS) -> bool:
        """True when ``line`` draws no reply for its own run ID within ``seconds``."""
        run = line.split(" ")[1] if SPACE in line else ""
        self.send(line)
        return self.expect(run, seconds) is None

    def serves(self) -> bool:
        """True when a fresh handshake is answered with the enrolled serial."""
        _, fields, _ = self.handshake()
        return len(fields) == 3 and fields[1] == self.serial  # noqa: PLR2004


def _out(bench: Bench, ident: str, ok: bool, detail: str, **metrics: float) -> Outcome:
    return Outcome(ident, Verdict.PASS if ok else Verdict.FAIL, bench.source, detail, dict(metrics))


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


def mbx09_reset(bench: Bench) -> Outcome:
    """After a target reset the mode flag drops; reattach restores service. Time it."""
    started = time.monotonic()
    bench.port.reset()
    lost = bench.port.peek(OFF_MODE, 1) == CLEAR
    served = False
    deadline = started + 5.0 * max(bench.scale, 0.2)
    while time.monotonic() < deadline and not served:
        try:
            bench.port.reattach()
            served = bench.serves()
        except OSError, TransportFailure:
            bench.sleep(0.05)
    recovery_ms = (time.monotonic() - started) * 1000.0
    return _out(
        bench, "MBX-09", served, f"mode_dropped={lost} recovery_ms={recovery_ms:.0f}",
        recovery_ms=recovery_ms,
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
) -> Report:
    """Run every check of ``phase``; abort first if the answering board is not ``serial``."""
    bench = Bench(port, serial, scale=scale)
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
            except TransportFailure as failure:
                lost = f"{failure.kind}: {failure}"
                outcome = Outcome(row.id, Verdict.BLOCKED, "blocked", lost)
        report.outcomes.append(outcome)
        emit(f"{outcome.id} {outcome.verdict.value} {outcome.source} {outcome.detail}")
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
