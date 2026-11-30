"""Mailbox HIL checks run against a modelled Gateway; hardware results come from `hil mailbox`."""

import json
import time
from pathlib import Path

import pytest

from tools import mailbox_hil as hil
from tools.adapters.updi_mailbox import Recovery, TransportFailure

SERIAL = "42032240221023150129012600000000"
OFF_MODE, OFF_RX_FULL, OFF_TX_FULL, OFF_TX_LEN, OFF_RX_LEN, OFF_RX, OFF_TX = 1, 2, 3, 4, 5, 6, 261
PREFIX = "[GATEWAY] UART1 "


class FakeGateway:
    """MailboxPort model: consumes rx at once, answers `@H`, drops replies while tx is full."""

    def __init__(self, state: str = "BLOCKED") -> None:
        """Start attached with block mode on."""
        self.mem = bytearray(391)
        self.mem[0] = 0xB1
        self.mem[OFF_MODE] = 1
        self.state = state
        self.pokes: list[tuple[int, int]] = []
        self.dropped = 0
        self.fail_after: int | None = None
        self.calls = 0
        self.legacy: bytes = b""
        self.armed: str | None = None
        self.resets = 0
        self.dead = False
        self.pending: tuple[str, float] | None = None  # reply waiting for tx, with its deadline

    def _service(self) -> None:
        """Firmware step: expire a stalled reply, publish it when tx frees, else consume rx."""
        if self.pending and self.mem[OFF_TX_FULL] == 0:
            text, _ = self.pending
            self.pending = None
            self._say(text)
        if self.pending and time.monotonic() > self.pending[1]:
            self.pending = None
            self.dropped += 1
        if self.pending is None and self.mem[OFF_RX_FULL]:
            self._consume()
            self._service()

    def _tick(self) -> None:
        self.calls += 1
        if self.fail_after is not None and self.calls > self.fail_after:
            raise TransportFailure("transport", "adapter vanished")

    def _say(self, text: str) -> None:
        if self.mem[OFF_TX_FULL]:
            if self.pending is None:
                self.pending = (text, time.monotonic() + 2.0 * 0.001)
            else:
                self.dropped += 1
            return
        raw = text.encode() + b"\n"
        self.mem[OFF_TX : OFF_TX + len(raw)] = raw
        self.mem[OFF_TX_LEN] = len(raw)
        self.mem[OFF_TX_FULL] = 1

    def _consume(self) -> None:
        length = self.mem[OFF_RX_LEN]
        text = bytes(self.mem[OFF_RX : OFF_RX + length]).decode(errors="replace")
        self.mem[OFF_RX_FULL] = 0
        frame = text.rsplit("@", 1)[-1].rstrip("\n") if "@" in text else ""
        parts = frame.split(" ")
        valid_run = (
            len(parts) == 2
            and parts[0] == "H"
            and len(parts[1]) == 8
            and parts[1] == parts[1].upper()
            and parts[1] != "00000000"
        )
        if valid_run:
            self.armed = parts[1] if self.state == "READY" else None
            self._say(f"{PREFIX}{parts[1]} READY {SERIAL} {self.state}")
        elif len(parts) == 5 and parts[0] in "SR" and parts[1] == self.armed:
            self.armed = None
            size, version = int(parts[2], 16), int(parts[3], 16)
            if parts[0] == "R":
                self._say(f"{PREFIX}{parts[1]} ERROR journal no-matching-install")
            elif size == 0 or version == 0 or size > 0x20000:
                self._say(f"{PREFIX}{parts[1]} ERROR sealing invalid-image")

    def put(self, data: bytes, timeout: float = 5.0) -> None:
        """Hand a line to the firmware."""
        self._tick()
        for start in range(0, len(data), 255):
            self._service()
            if self.mem[OFF_RX_FULL]:
                raise TransportFailure("block", "firmware did not consume the previous block")
            part = data[start : start + 255]
            self.mem[OFF_RX_LEN] = len(part)
            self.mem[OFF_RX : OFF_RX + len(part)] = part
            self.mem[OFF_RX_FULL] = 1
            self._service()

    def get(self) -> bytes:
        """Collect the pending line."""
        self._tick()
        self._service()
        if not self.mem[OFF_TX_FULL]:
            return b""
        out = bytes(self.mem[OFF_TX : OFF_TX + self.mem[OFF_TX_LEN]])
        self.mem[OFF_TX_FULL] = 0
        self._service()
        return out

    def peek(self, offset: int, length: int) -> bytes:
        """Read mailbox bytes."""
        self._tick()
        return bytes(self.mem[offset : offset + length])

    def poke(self, offset: int, value: int) -> None:
        """Write one mailbox byte."""
        self._tick()
        self.pokes.append((offset, value))
        self.mem[offset] = value
        if offset == OFF_RX_FULL and value and self.mem[OFF_RX_LEN] == 0:
            self.mem[OFF_RX_FULL] = 0  # firmware releases an empty block
        self._service()

    def reset(self, timeout: float = 2.0) -> Recovery:
        """Canonical reset: the firmware restarts with block mode on, or never comes back."""
        self._tick()
        self.resets += 1
        if self.dead:
            raise TransportFailure("recovery", "mailbox not operational after reset")
        self.mem[OFF_MODE] = 1
        return Recovery(halted=True, resume_ms=3.0, operational_ms=9.0)

    def reattach(self) -> None:
        """Probe and enable."""
        self._tick()
        self.mem[OFF_MODE] = 1

    def set_block(self, *, on: bool) -> None:
        """Switch path."""
        self._tick()
        self.mem[OFF_MODE] = int(on)

    def legacy_send(self, data: bytes) -> None:
        """Legacy path answers the same handshake."""
        self._tick()
        text = data.decode().rstrip("\n")
        run = text.split(" ")[1]
        self.legacy = f"{PREFIX}{run} READY {SERIAL} {self.state}\n".encode()

    def legacy_recv(self, timeout: float) -> bytes:
        """Return the pending legacy reply."""
        self._tick()
        out, self.legacy = self.legacy, b""
        return out

    def close(self) -> None:
        """Nothing to release."""


@pytest.fixture
def bench() -> hil.Bench:
    """A bench over the fake with all waits shrunk."""
    return hil.Bench(FakeGateway(), SERIAL, scale=0.001)


def test_handshake_parses_ready_line_and_latency(bench: hil.Bench) -> None:
    """A fresh run ID gets READY, the enrolled serial and the readiness label."""
    run, fields, latency = bench.handshake()
    assert len(run) == 8
    assert fields == ["READY", SERIAL, "BLOCKED"]
    assert latency >= 0


def test_serial_mismatch_is_fail(bench: hil.Bench) -> None:
    """A different board's serial fails the identity check."""
    bench.serial = "00" * 16
    assert hil.mbx20_handshake(bench).verdict is hil.Verdict.FAIL


def test_no_reply_within_window_is_pass_for_run0(bench: hil.Bench) -> None:
    """Run 0 is ignored, and the board still answers a real handshake afterwards."""
    assert hil.mbx21_run_zero(bench).verdict is hil.Verdict.PASS


def test_stale_line_is_not_a_reply(bench: hil.Bench) -> None:
    """A line left by a crashed host is discarded by run ID, not read as the answer."""
    assert hil.mbx10_stale_session(bench).verdict is hil.Verdict.PASS
    assert any(off == OFF_TX_FULL and value == 1 for off, value in bench.port.pokes)  # type: ignore[attr-defined]


def test_malformed_frames_get_no_reply_and_parser_recovers(bench: hil.Bench) -> None:
    """Every malformed shape is ignored and the next valid handshake works."""
    assert hil.mbx22_malformed(bench).verdict is hil.Verdict.PASS
    assert hil.mbx23_resync(bench).verdict is hil.Verdict.PASS


def test_reattach_after_reset_recovers_with_timing(bench: hil.Bench) -> None:
    """Reset clears the mode; reattach restores service and records recovery time."""
    outcome = hil.mbx09_reset(bench)
    assert outcome.verdict is hil.Verdict.PASS
    assert outcome.metrics["recovery_ms"] >= 0


def test_percentiles_known_values() -> None:
    """Inclusive quantiles over 1..100."""
    stats = hil.percentiles([float(i) for i in range(1, 101)])
    assert stats["p50"] == 50.5
    assert stats["p95"] == pytest.approx(95.05)
    assert stats["max"] == 100.0
    assert stats["n"] == 100


def test_catalog_ids_unique_and_non_hardware_rows_have_reason() -> None:
    """Every row has an ID once; rows without a check say why."""
    ids = [row.id for row in hil.CATALOG]
    assert len(ids) == len(set(ids))
    assert all(row.reason for row in hil.CATALOG if row.check is None)


def test_wrong_serial_aborts_run(tmp_path: Path) -> None:
    """A different board answering stops the run before any fault injection."""
    port = FakeGateway()
    with pytest.raises(PermissionError):
        hil.run_phase(
            port, "A", serial="11" * 16, evidence=tmp_path, emit=lambda _l: None, scale=0.001
        )
    assert port.pokes == []


def test_transport_loss_blocks_remaining_checks(tmp_path: Path) -> None:
    """A vanished adapter turns the remaining rows BLOCKED and still writes evidence."""
    port = FakeGateway()
    port.fail_after = 40
    report = hil.run_phase(
        port, "A", serial=SERIAL, evidence=tmp_path, emit=lambda _l: None, scale=0.001
    )
    verdicts = {o.id: o.verdict for o in report.outcomes}
    assert hil.Verdict.BLOCKED in verdicts.values()
    assert not any(
        v is hil.Verdict.PASS and o.source == "blocked"
        for o in report.outcomes
        for v in [o.verdict]
    )
    assert list(tmp_path.glob("*.json"))


def test_full_phase_a_on_model_passes_and_writes_evidence(tmp_path: Path) -> None:
    """The whole phase runs on the model; evidence JSON holds every catalog row."""
    report = hil.run_phase(
        FakeGateway(), "A", serial=SERIAL, evidence=tmp_path, emit=lambda _l: None, scale=0.001
    )
    assert not [o for o in report.outcomes if o.verdict is hil.Verdict.FAIL]
    data = json.loads(next(tmp_path.glob("*.json")).read_text())
    assert {row["id"] for row in data["outcomes"]} >= {"MBX-01", "MBX-20", "MBX-11"}
    assert data["source"] == "host-model"


@pytest.fixture
def staged_bench() -> hil.Bench:
    """A READY Gateway model with an image to stage."""
    image = hil.Image(bytes(range(64)), 2)
    return hil.Bench(FakeGateway("READY"), SERIAL, scale=0.001, image=image)


def test_phase_b_rows_pass_on_the_ready_model(staged_bench: hil.Bench) -> None:
    """READY, single-use handshake, invalid images and R without history behave per contract."""
    for check in (
        hil.mbx25_ready_after_key,
        hil.mbx26_single_use,
        hil.mbx27_invalid_image,
        hil.mbx30_recover_no_match,
    ):
        outcome = check(staged_bench)
        assert outcome.verdict is hil.Verdict.PASS, outcome


def test_phase_b_without_an_image_is_blocked_not_passed() -> None:
    """A missing image never turns an S-path row into a PASS."""
    bench = hil.Bench(FakeGateway("READY"), SERIAL, scale=0.001)
    assert hil.mbx27_invalid_image(bench).verdict is hil.Verdict.BLOCKED


def test_image_start_frame_uses_hex_words() -> None:
    """S/R frames carry size, version and CRC-32 as 8-digit upper-case hex."""
    image = hil.Image(b"abc", 2)
    assert image.start("0000000A") == "@S 0000000A 00000003 00000002 352441C2"
    assert image.start("0000000A", "R", crc=1).endswith("00000001")


def test_missing_mailbox_after_reset_blocks_that_row_not_the_run(tmp_path: Path) -> None:
    """An OSError from reattach is a typed BLOCKED row; the run still writes evidence."""

    class Gone(FakeGateway):
        def reattach(self) -> None:
            raise OSError("Gateway firmware publishes no mailbox")

    report = hil.run_phase(
        Gone(), "A", serial=SERIAL, evidence=tmp_path, emit=lambda _l: None, scale=0.001
    )
    row = {o.id: o for o in report.outcomes}["MBX-10"]
    assert row.verdict is hil.Verdict.BLOCKED
    assert list(tmp_path.glob("*.json"))


def test_stress_handshakes_report_success_rate_and_latency(bench: hil.Bench) -> None:
    """N sequential handshakes give a success count and latency percentiles."""
    outcome = hil.stress_handshakes(bench, 25)
    assert outcome.verdict is hil.Verdict.PASS
    assert outcome.metrics["ok"] == 25
    assert outcome.metrics["n"] == 25
    assert {"p50", "p95", "p99", "max"} <= set(outcome.metrics)


def test_stress_junk_blocks_keep_the_parser_alive(bench: hil.Bench) -> None:
    """Full-size junk blocks each followed by a handshake never wedge the mailbox."""
    outcome = hil.stress_junk_blocks(bench, 10)
    assert outcome.verdict is hil.Verdict.PASS
    assert outcome.metrics["ok"] == 10


def test_stress_resets_report_recovery_times(bench: hil.Bench) -> None:
    """Repeated reset/recover cycles report mean and max recovery."""
    outcome = hil.stress_resets(bench, 4)
    assert outcome.verdict is hil.Verdict.PASS
    assert outcome.metrics["recovery_max_ms"] >= outcome.metrics["recovery_mean_ms"]


def test_soak_runs_for_its_period(bench: hil.Bench) -> None:
    """The soak handshakes on a fixed period and counts failures."""
    outcome = hil.soak(bench, seconds=2.0, period_s=0.5)
    assert outcome.verdict is hil.Verdict.PASS
    assert outcome.metrics["n"] >= 3


def test_reset_checks_use_the_canonical_reset_exactly_once_each(bench: hil.Bench) -> None:
    """MBX-09 resets once and reports the halt it saw and the recovery time."""
    outcome = hil.mbx09_reset(bench)
    assert outcome.verdict is hil.Verdict.PASS
    assert bench.port.resets == 1  # type: ignore[attr-defined]
    assert outcome.metrics["resume_ms"] == 3.0


def test_firmware_that_never_returns_is_a_fail_not_blocked(bench: hil.Bench) -> None:
    """A genuine recovery failure is a FAIL row; nothing retries or resets again."""
    bench.port.dead = True  # type: ignore[attr-defined]
    outcome = hil.mbx09_reset(bench)
    assert outcome.verdict is hil.Verdict.FAIL
    assert bench.port.resets == 1  # type: ignore[attr-defined]


def test_stress_resets_count_every_failure_and_percentiles(bench: hil.Bench) -> None:
    """100 cycles: success rate, latency percentiles and unexpected failures are reported."""
    outcome = hil.stress_resets(bench, 100)
    assert outcome.verdict is hil.Verdict.PASS
    assert outcome.metrics["ok"] == 100
    assert outcome.metrics["unexpected"] == 0
    assert outcome.metrics["halted_seen"] == 100
    assert outcome.metrics["p99"] == 9.0
    assert bench.port.resets == 100  # type: ignore[attr-defined]


def test_link_loss_during_stress_still_writes_evidence(tmp_path: Path) -> None:
    """A UPDI drop mid-soak turns that stress row BLOCKED and keeps the finished rows."""
    probe = FakeGateway()
    hil.run_phase(
        probe, "A", serial=SERIAL, evidence=tmp_path / "p", emit=lambda _l: None, scale=0.001
    )
    port = FakeGateway()
    port.fail_after = probe.calls + 60  # the link drops inside the stress rows
    report = hil.run_phase(
        port,
        "A",
        serial=SERIAL,
        evidence=tmp_path,
        emit=lambda _l: None,
        scale=0.001,
        stress=hil.STRESS,
    )
    assert report.outcomes[-1].id == "STRESS_HANDSHAKES"
    assert report.outcomes[-1].verdict is hil.Verdict.BLOCKED
    assert next(tmp_path.glob("*.json")).exists()
