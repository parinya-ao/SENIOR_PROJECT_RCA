# Mailbox HIL Verification Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking. Copy this file to `docs/superpowers/plans/2026-11-30-mailbox-hil.md` as the first execution step.

**Goal:** Verify every applicable Mailbox requirement (UPDI SRAM mailbox transport + the Gateway command protocol carried over it) on the real enrolled Gateway, with numeric metrics and reproducible evidence, and fix any defect found test-first.

**Architecture:** One in-process HIL driver talks to the Gateway through the real `upditerm` UPDI class and `block_link.BlockLink` (the production transport), wrapped by a thin adapter port so check logic is host-testable. A requirement catalog (`MBX-xx`) maps each requirement to one check function returning PASS/FAIL/BLOCKED plus measurements. A new `hil mailbox` command runs a phase, writes JSON evidence + transcript. Gateway-only key provisioning is added as `hil provision-gateway` (digest-approved), reusing the existing USERROW helpers.

**Tech Stack:** Python 3.14 (uv `--locked`, typer, pytest, mypy --strict, ruff, tach), AVR C++17 firmware (PlatformIO `sender` env), host C++ tests (ASan/UBSan).

**Spec:** the user request in this session + `CLAUDE.md` (hardware safety) + mailbox contract in `src/sender/updi_block.h` / `third_party/upditerm/block_link.py` + command contract in `src/sender/fota_uart.h` / `src/sender/fota_uart_image.h`.

## Context

The Gateway (Sender) firmware exposes a 390-byte SRAM mailbox (`UpdiMailbox`, magic `0xB1`, address published in GPIOR0/1) that the host reads/writes over UPDI. Commands (`@H`, `@S`, `@R`, `D` replies) and firmware lines (`READY`, `GET`, `STAGE`, `ERROR …`, `HEARTBEAT`) ride on it. Only host tests cover it today (`tests/fota/updi_block_test.cpp`, `tests/unit/test_block_link.py`, `tests/unit/test_sender_uart.py`); hardware evidence so far is one handshake latency (132 ms) and block write rates. No Receiver is available.

User decisions (2026-11-30):
- Provision the lab HMAC key into the Gateway's erased USERROW (digest-approved) so `S`/`R` paths become reachable.
- RF TX at 915 MHz with no Receiver present is authorized (verifies `ERROR start no-reply`, `HEARTBEAT`, `BUSY`).
- UPDI target resets are allowed freely during the suite.
- **Blanket authorization (user, 2026-11-30): "allow all permission about board and hardware".** For this campaign the executor may run every digest-gated `hil` write (Gateway reflash via `hil flash-gateway`, Gateway USERROW key via `hil provision-gateway`), UPDI resets and RF TX without pausing: run the prepare step, record the printed digest in the evidence log, then apply with that same digest. The tools' safety invariants still hold: only the enrolled Gateway serial, page-scoped writes, readback verification, USERROW written only when erased, no fuse/BOOT/BOD/calibration/factory-identity changes, no chip erase. Any write outside those (e.g. fuses, Receiver) is out of scope and needs a new request.

## Global Constraints

- Gateway identity = AVR serial `42032240221023150129012600000000` from `hardware/enrollment.toml`; resolve the port only via `tools.adapters.board_discovery.port_for(DeviceRole.GATEWAY)`. Never trust `/dev/ttyUSB*` names.
- Serial access: wrap hardware commands in `sg dialout -c '<cmd>'` if plain access reports NO_RW.
- Never flash, write fuses/EEPROM/USERROW, or chip-erase outside `hil` commands that print an approval digest. Under the blanket authorization the executor applies Gateway digests itself and logs each one; never touch fuses, BOOT/BOD/calibration/factory identity.
- Lab key: `~/.config/rca-fota-lab/fota.key` (mode 600, 32 bytes). Never print it. Write only to an erased (all `0xFF`) USERROW; refuse any other content (`fota_hil.userrow_actions`).
- Firmware sender journal (EEPROM) writes caused by `S`/`R` commands are firmware behavior under the user's RF authorization; record them, never write EEPROM from the host.
- Host tests and simulation never count as hardware results. Every evidence row carries `source: "hardware" | "host" | "blocked"`. Never mark an unexecuted check PASS.
- Mailbox constants (verbatim): `MAGIC=0xB1`, offsets `magic 0, mode 1, rx_full 2, tx_full 3, tx_len 4, rx_len 5, rx 6, tx 261`, `RX_BYTES=255`, `TX_BYTES=128`, firmware output wait `kOutputWaitMs=2000`, UART chunk wait `kUartWaitMs=8000`, `kUartAttempts=2`, start timeout `kTimingStartTimeoutMs=20000`, heartbeat interval 5000 ms, host put wait `WAIT_SECONDS=5.0`, `REPEAT_MAX=256`.
- Done = `mise run check` green + every applicable `MBX-xx` PASS from a hardware run in the same final evidence set.
- Build note: `mise run build` refuses when `artifacts/fota` holds an older golden; use `FOTA_ARTIFACTS_DIR=<scratchpad>` for build-only work.

## Requirement Catalog (discovered from code)

Phases: **A** = before key (current state), **B** = key provisioned, no RF needed, **C** = key + RF TX, no Receiver.

| ID | Requirement (source) | Phase | Hardware applicable |
|----|----|----|----|
| MBX-01 | Firmware publishes mailbox address in GPIOR0/1 inside SRAM 0x4000–0x7FFF, magic 0xB1 (`fota_app.cpp:150`, `BlockLink.probe`) | A | yes |
| MBX-02 | Host `enable` sets mode=1, `disable` sets 0; with mode 0 the legacy single-byte UPDI UART path still answers `@H` (`GatewayUartIo::Get/SendByte`) | A | yes |
| MBX-03 | Host→MCU block delivered byte-exact; firmware clears `rx_full` after consuming; measure consume latency | A | yes |
| MBX-04 | `rx_full=1` with `rx_len=0` is released without delivering data (`UpdiBlock::Get`) | A | yes (fault inject) |
| MBX-05 | Payload >255 B is split into mailbox-sized blocks and reassembled (`BlockLink.put`); 300 B junk + `@H` still answers | A | yes |
| MBX-06 | MCU→host line ends `\n`, `1 ≤ tx_len ≤ 128`, host clears `tx_full` (`Finish`, `BlockLink.get`) | A | yes |
| MBX-07 | Backpressure: uncollected `tx_full` makes the next firmware line wait ≤2000 ms then drop; no partial/stale line afterwards; next command works (`SendByte`, `Restart`) | A | yes (fault inject) |
| MBX-08 | While firmware blocks on output it does not consume rx; host `put(timeout=1.0)` raises `BlockError("firmware did not consume…")` | A | yes (fault inject) |
| MBX-09 | Target reset clears `mode`; host detects `BlockError("target left block mode…")`; re-probe+enable restores service; measure reset→first READY | A | yes |
| MBX-10 | Stale session (mode=1, stale `tx_full` line left by crashed host) does not break a fresh session: stale line is not misattributed (run-ID filter) and handshake succeeds | A | yes (fault inject) |
| MBX-11 | Store readback mismatch retries 3× then `BlockError` (`_store`) | — | no: host-side retry, no hardware fault source; host test `test_put_detects_a_corrupted_store_and_retries_then_fails` |
| MBX-12 | Firmware line >127 chars truncated (`PutByte`) | — | no: production lines ≤111 chars (`line[112]`); host test in `updi_block_test.cpp` |
| MBX-20 | `@H <run>` → `[GATEWAY] UART1 <run> READY <32-hex serial> <state>`, serial == enrollment; state `BLOCKED` pre-key | A | yes |
| MBX-21 | `@H 00000000` (run 0) is ignored: no reply within 1500 ms | A | yes |
| MBX-22 | Malformed frames ignored, parser recovers: unknown op `@X`, lowercase hex, 7-digit hex, trailing field on `H`, missing `@`, non-printable byte, frame > `32+2*chunk` chars | A | yes |
| MBX-23 | `@` mid-frame resynchronizes (`garbage@H <run>\n` answers) | A | yes |
| MBX-24 | `S`/`R` ignored when not ready (pre-key `BLOCKED`) | A | yes |
| MBX-25 | Post-key handshake state = `READY` (or `PENDING` if journal holds pending) | B | yes |
| MBX-26 | `S` without a fresh handshake, with a stale run, or reused after one `S` (single-use) is ignored | B | yes |
| MBX-27 | `S` with size 0, size > transferable, or version 0 → `ERROR sealing invalid-image` | B | yes |
| MBX-28 | `S` valid args, host serves `GET` with bad CRC / wrong seq → firmware retries once (2 attempts × 8000 ms) → `ERROR sealing uart-chunk-failed`; host silent → same | B | yes |
| MBX-29 | `S` image whose served bytes mismatch declared CRC → `ERROR sealing invalid-image` | B | yes |
| MBX-30 | `R` with no journal header → `ERROR journal no-matching-install` | B | yes |
| MBX-31 | `S` valid → `STAGE starting`, RF START sent, `HEARTBEAT` ≥ every 5000 ms, `@H` meanwhile → `BUSY`, ends `ERROR start no-reply` ≈20000 ms | C | yes |
| MBX-32 | After start no-reply: record journal-derived handshake state; follow-up `S`/`R` behaves per state (`READY`→new start allowed; `PENDING`→`S` gives `ERROR journal pending-install`, `R` matching image proceeds) | C | yes |
| MBX-33 | UPDI reset mid-run: firmware restarts, mailbox re-attaches, handshake state consistent with journal | C | yes |
| MBX-34 | Successful install path (`START`, `PAGE`, `VERIFIED`, `REMOTE …`, `HISTORICAL`) | — | BLOCKED: needs a Receiver |

Metrics recorded per run: command coverage (distinct command variants exercised ÷ catalogued variants for `H`,`S`,`R`,`D`), success rate and failure count for stress, latency p50/p95/p99/max (handshake round trip, rx consume), throughput (bytes/s host→SRAM), recovery time (reset → first READY, ms), stress counts.

Stress (phase A, repeated in final regression): 1000 sequential handshakes; 200 × 255-byte junk blocks each followed by `@H`; 10-minute soak, one handshake every 500 ms; 50 reset/recover cycles.

## Review Focus

- Stale `tx_full` from a previous host session read by the next session → must be filtered by run ID, never parsed as the new reply (MBX-10, Task 3 check + host test `test_stale_line_is_not_a_reply`).
- Host process killed mid-`put` leaving `rx_full=1` with partial data → next session must still handshake (Task 3 check `mbx10_stale_session` also injects `rx_full=1`, `rx_len=3`, `rx="xx\n"`).
- UPDI link loss mid-suite (adapter re-enumeration, seen on this bench 2026-11-30) → runner marks remaining checks BLOCKED with the transport error, never PASS/FAIL, and evidence file is still written (Task 4 test `test_transport_loss_blocks_remaining_checks`).
- Gateway power-cycle resets SRAM but GPIOR still points at the same address → probe must re-read magic, not cache base (Task 3 check MBX-09 re-probes; host test `test_reprobe_after_reset_reads_magic`).
- Wrong board on the port (Receiver plugged alone) → handshake serial mismatch → abort before any fault injection or key write (Task 4 test `test_wrong_serial_aborts_run`).

---

### Task 1: Bench preflight (no code)

- [ ] **Step 1:** `sg dialout -c 'mise run hil doctor --probe'` → Gateway found by serial `4203…0000`. If absent: stop, report BLOCKED (bench).
- [ ] **Step 2:** Build sender: `FOTA_ARTIFACTS_DIR=<scratchpad>/art mise run build`; `sg dialout -c 'mise run hil backup gateway'`; compare flash readback vs built sender hex. Equal → record sha256. Different → `mise run hil flash-gateway` (prints digest) → log digest → `--apply --approval <digest>` → readback PASS.
- [ ] **Step 3:** Record baseline in evidence notes: firmware sha256, USERROW erased (yes/no, via `_read_userrow` path in doctor/backup), UPDI baud.

### Task 2: Mailbox adapter port

**Files:**
- Create: `tools/adapters/updi_mailbox.py`
- Test: `tests/unit/test_updi_mailbox.py`
- Modify: `tach.toml` (only if `mise run lint` flags the new module)

**Interfaces:**
- Produces:
  - `class MailboxPort(Protocol)`: `put(data: bytes, timeout: float = 5.0) -> None`, `get() -> bytes`, `peek(offset: int, length: int) -> bytes`, `poke(offset: int, value: int) -> None`, `reset() -> None`, `reattach() -> None`, `legacy_send(data: bytes) -> None`, `legacy_recv(timeout: float) -> bytes`, `close() -> None`.
  - `class UpdiMailbox` implements it via `upditerm.SerialUPDI(port, baud, block=True)` + its `BlockLink`; loads `third_party/upditerm/upditerm.py` by path exactly like `tests/unit/test_block_link.py::_load`.
  - `open_mailbox(port: str, baud: int = 115200) -> UpdiMailbox`; raises `OSError` when probe finds no mailbox.
  - Errors surface as `TransportFailure(RuntimeError)` wrapping `TransportError`/`BlockError`, with `.kind` in `{"transport", "block"}`.

- [ ] **Step 1: Failing tests** (reuse the fake UPDI from `tests/unit/test_block_link.py`; move it to `tests/unit/fake_updi.py` if import is cleaner): `test_put_then_get_roundtrip_uses_block_link`, `test_block_error_becomes_transport_failure_kind_block`, `test_reattach_reprobes_and_enables`, `test_open_without_mailbox_raises_oserror`.
- [ ] **Step 2:** `uv run --locked --no-sync pytest tests/unit/test_updi_mailbox.py -v` → FAIL (module missing).
- [ ] **Step 3:** Implement. `reattach()` = `SerialUPDI.attach_block(True)` then assert link present.
- [ ] **Step 4:** Same pytest → PASS; `mise run lint` → clean.
- [ ] **Step 5:** Commit `test: add UPDI mailbox HIL adapter port`.

### Task 3: Requirement catalog and checks

**Files:**
- Create: `tools/mailbox_hil.py`
- Test: `tests/unit/test_mailbox_hil.py`

**Interfaces:**
- Consumes: `MailboxPort`, `TransportFailure` (Task 2).
- Produces:
  - `class Verdict(StrEnum)`: `PASS`, `FAIL`, `BLOCKED`, `NOT_APPLICABLE`.
  - `@dataclass(frozen=True) class Outcome`: `id: str`, `verdict: Verdict`, `source: Literal["hardware","host","blocked"]`, `detail: str`, `metrics: dict[str, float]`.
  - `@dataclass(frozen=True) class Requirement`: `id: str`, `text: str`, `phase: Literal["A","B","C"] | None`, `check: Callable[[Bench], Outcome] | None`, `reason: str | None` (for N/A or BLOCKED rows: MBX-11, MBX-12, MBX-34).
  - `CATALOG: tuple[Requirement, ...]` — rows exactly as the table above.
  - `class Bench`: holds `port: MailboxPort`, `serial: str`, `firmware: ValidatedFirmware | None`, `transcript: list[str]`; helpers `handshake(run: str | None = None) -> tuple[str, list[str], float]` (returns run, fields, latency_ms), `command(line: str) -> None`, `expect(run: str, timeout: float) -> list[str] | None` (filters `[GATEWAY] UART1 <run> `), `serve(run, *, corrupt_crc=False, wrong_seq=False, silent=False, payload: bytes) -> list[str]` (answers `GET seq off len` with `@D run seq crc hex` until a terminal line; reuse `tools.sender_transfer` framing helpers if they exist, else CRC via `zlib.crc32`).
  - `percentiles(samples: list[float]) -> dict[str, float]` keys `p50,p95,p99,max,n`.
  - `coverage(outcomes) -> float`: exercised variants ÷ catalogued variants (`H`, `H-run0`, `H-malformed`, `S-invalid`, `S-unready`, `S-stale`, `S-chunk-fail`, `S-crc`, `S-start`, `R-nomatch`, `R-recover`, `D-good`, `D-badcrc`, `D-badseq`).
- One function per catalog row: `mbx01_probe(bench)`, … `mbx33_reset_mid_run(bench)`. Stress functions: `stress_handshakes(bench, n=1000)`, `stress_junk_blocks(bench, n=200)`, `soak(bench, minutes=10, period_s=0.5)`, `stress_resets(bench, n=50)`.
- Fault injection uses only `poke/peek` on mailbox offsets and `reset()`; never other addresses.

- [ ] **Step 1: Failing tests** with a scripted `FakePort` (queue of canned firmware lines + recorded pokes): `test_handshake_parses_ready_line_and_latency`, `test_serial_mismatch_is_fail`, `test_no_reply_within_window_is_pass_for_run0`, `test_stale_line_is_not_a_reply`, `test_reprobe_after_reset_reads_magic`, `test_percentiles_known_values` (samples `[1..100]` → p50 50.5, p95 95.05, max 100 — `statistics.quantiles(method="inclusive")`), `test_catalog_ids_unique_and_na_rows_have_reason`, `test_coverage_counts_variants`.
- [ ] **Step 2:** `uv run --locked --no-sync pytest tests/unit/test_mailbox_hil.py -v` → FAIL.
- [ ] **Step 3:** Implement checks; each check catches `TransportFailure` → `Outcome(BLOCKED, source="blocked")`.
- [ ] **Step 4:** pytest → PASS; `mise run lint` clean.
- [ ] **Step 5:** Commit `test: add mailbox HIL requirement catalog and checks`.

### Task 4: `hil mailbox` command and evidence

**Files:**
- Modify: `tools/hil_app.py` (new `@hil_app.command("mailbox")`)
- Modify: `tools/mailbox_hil.py` (add `run_phase`)
- Test: `tests/unit/test_mailbox_hil.py`

**Interfaces:**
- Produces: `run_phase(port: MailboxPort, phase: str, *, stress: bool, firmware: ValidatedFirmware | None, emit: Callable[[str], None]) -> Report`; `Report` = `outcomes: list[Outcome]`, `metrics: dict`, `started/ended: str (UTC ISO)`, `firmware_sha256: str`, `serial: str`.
- CLI: `mise run hil mailbox --phase A|B|C [--stress] [--image <receiver.hex> --version N]` → resolves port by serial, aborts on serial mismatch before any fault injection, writes `hardware/evidence/mailbox/<UTC>-phase<P>.json` + `.log` transcript, prints a table `ID VERDICT SOURCE DETAIL` and summary `PASS=n FAIL=n BLOCKED=n N/A=n coverage=x%`. Exit 0 only when FAIL=0.

- [ ] **Step 1: Failing tests:** `test_wrong_serial_aborts_run` (no pokes recorded), `test_transport_loss_blocks_remaining_checks` (fake raises after 3rd check → rest BLOCKED, evidence still written to `tmp_path`), `test_exit_code_nonzero_on_fail`.
- [ ] **Step 2:** pytest → FAIL. **Step 3:** implement. **Step 4:** pytest → PASS, `mise run lint` clean.
- [ ] **Step 5:** Commit `feat: add hil mailbox command with JSON evidence`.

### Task 5: Phase A on hardware (pre-key)

- [ ] **Step 1:** `sg dialout -c 'mise run hil mailbox --phase A --stress'`.
- [ ] **Step 2:** Expected: MBX-01…10, 20…24 PASS, handshake state `BLOCKED`. Any FAIL → Task 8 loop, then rerun this task.
- [ ] **Step 3:** Commit evidence `test: record mailbox HIL phase A evidence`.

### Task 6: Gateway-only key provisioning

**Files:**
- Modify: `tools/fota_hil.py` (add `provision_gateway(emit, args) -> None`)
- Modify: `tools/hil_app.py` (`@hil_app.command("provision-gateway")` with `--key-file`, `--apply`, `--approval`)
- Test: `tests/unit/test_hil_plan.py` (or nearest existing fota_hil test file)

**Interfaces:**
- Consumes existing: `_key_file`, `read_snapshot(emit, "gateway", expected_fuses=enrolled_fuses("gateway"), label=…)`, `_read_userrow`, `userrow_actions`, `_write_userrows`, `note`, `digest`, `authorize`.
- Plan dict: `{"operation": "provision-gateway", "gateway_serial": <hex>, "mcu_before_sha256": {...}, "userrow_writes": {"gateway": sha(key)}}`. Prepare prints `Approval digest <d>`; apply refuses a non-matching digest, writes only when USERROW erased, verifies readback, `require_preserved` (flash/fuses/EEPROM untouched).

- [ ] **Step 1: Failing tests:** `test_provision_gateway_prepare_prints_digest_without_writing`, `test_provision_gateway_refuses_wrong_digest`, `test_provision_gateway_refuses_non_erased_userrow`, `test_provision_gateway_noop_when_key_already_present` (USERROW == key → no write, PASS).
- [ ] **Step 2:** FAIL. **Step 3:** implement. **Step 4:** PASS + `mise run lint`.
- [ ] **Step 5:** Commit `feat: add digest-approved Gateway-only USERROW key provisioning`.
- [ ] **Step 6 (hardware, pre-authorized):** `sg dialout -c 'mise run hil provision-gateway --key-file ~/.config/rca-fota-lab/fota.key'` → log digest → `--apply --approval <digest>` → expect `PASS … readback`.

### Task 7: Phases B and C on hardware

- [ ] **Step 1:** Receiver test image: build artifacts into scratch (`FOTA_ARTIFACTS_DIR`), pick app V2 hex + version.
- [ ] **Step 2:** `sg dialout -c 'mise run hil mailbox --phase B --image <hex> --version 2'` → MBX-25…30 PASS.
- [ ] **Step 3:** (RF pre-authorized) `sg dialout -c 'mise run hil mailbox --phase C --image <hex> --version 2'` → MBX-31…33 PASS; record start-timeout ms, heartbeat intervals, journal state observed after no-reply.
- [ ] **Step 4:** Commit evidence.

### Task 8: Defect loop (runs whenever a hardware check FAILs)

- [ ] **Step 1:** superpowers:systematic-debugging — reproduce on hardware twice, read transcript, locate root cause (firmware `updi_block.h` / `fota_app.cpp` / `fota_uart*.h`, or host `block_link.py` / adapter).
- [ ] **Step 2:** Red: add the smallest host test at the owning seam (`tests/fota/updi_block_test.cpp`, `tests/fota/*uart*`/e2e test, or `tests/unit/test_block_link.py`) reproducing the hardware symptom; `mise run test` shows that test failing for the expected reason.
- [ ] **Step 3:** Green: minimal fix; `mise run test` passes. Firmware change: rebuild, `hil flash-gateway` digest → log → apply → readback PASS.
- [ ] **Step 4:** Rerun the failing phase, then full regression (Task 9). Commit `fix: <root cause>` with the test.
- [ ] If the root cause needs reference-protocol change (`../POC_protocol_FOTA`), stop and report per CLAUDE.md order instead of patching RCA.

### Task 9: Final regression and report

- [ ] **Step 1:** `mise run check` → green.
- [ ] **Step 2:** Final hardware set on the final firmware: phase A `--stress`, B, C in one sitting; all evidence files share the firmware sha256.
- [ ] **Step 3:** Write `hardware/evidence/mailbox/REPORT.md`: per-ID PASS/FAIL/BLOCKED/N/A with source, numeric metrics (coverage %, success rate x/N, latency p50/p95/p99/max ms, throughput B/s, recovery ms mean/max, soak duration and failures), defects found + fixing commits, explicit BLOCKED list (MBX-34: Receiver) and host-only rows (MBX-11, MBX-12).
- [ ] **Step 4:** Commit `docs: mailbox HIL verification report`. Update memory `hil-bench-state.md` (key now provisioned on Gateway, evidence path).

## Verification

- Host: `mise run check` green; new unit tests in `tests/unit/test_updi_mailbox.py`, `tests/unit/test_mailbox_hil.py`, provisioning tests.
- Hardware: three evidence JSONs under `hardware/evidence/mailbox/` from the final firmware, each with FAIL=0, all applicable rows PASS with `source: "hardware"`, reproducible via `sg dialout -c 'mise run hil mailbox --phase <P> [...]'`.
- Done is not claimed if any applicable row is BLOCKED by bench trouble; report it as BLOCKED with the error instead.
