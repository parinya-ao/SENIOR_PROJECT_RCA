# Interactive Sender Upload Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking. First action after approval: copy this file to `docs/superpowers/plans/2026-12-01-interactive-sender-upload.md`.

**Goal:** `uv run python -u -m tools.sender [--debug]` (and `mise run upload`) lists the Receiver images in `artifacts/fota/`, takes one selection and one confirmation, then runs the existing FOTA transfer to an authenticated result. It shows real-time telemetry on stdout and writes a detailed log to `logs/fota/`.

**Context:** Today an operator must call `send --version N` as a dry run, copy the digest, then run `send --approve DIGEST`. The version is typed by hand and can drift from the manifest. The new mode removes those manual steps. It changes no protocol, approval binding, or Receiver-side check.

**Architecture:** New interactive path in `tools/sender.py` that composes existing pieces. It uses `verified_artifacts` (`tools/fota_hil.py:83`), `validate_receiver`, `_approval`, `_physical` and `transfer`. Telemetry fields come from the existing `_Trace`/`_Progress`/`_page` in `tools/sender_transfer.py`, with additive fields only. Output goes through stdlib `logging`: one stdout handler (INFO, or DEBUG with `--debug`) and one file handler (always DEBUG). Legacy `send`/`doctor`/`recover` keep their current `print` output byte-for-byte except for the appended trace fields.

**Tech Stack:** Python 3.14, argparse, logging, pytest, tach, mise.

**Spec:** user messages in this session (second spec supersedes the first; user answer: observed frames only, example-style `[mm:ss.mmm] LEVEL` lines, **no progress bar, ASCII-only stdout**, since stdout is machine-processed).

## Global Constraints

- Only print events backed by a real Gateway UART frame. Never print per-fragment LoRa ACK/NACK/timeout, Receiver FSM state, or Bootloader state. None of them are reported.
- Tag every trace line `link=uart` (host<->Gateway UART only: `S`, `R`, `D`, `GET`, `HEARTBEAT`) or `link=lora` (Gateway-reported LoRa outcome: `START`, `STAGE`, `PAGE`, `VERIFIED`, `HISTORICAL`, `REMOTE`). `ERROR` gets `link=gateway`.
- No change to: `RUN_SECONDS`, frame order, sleep or timeout values, the handshake, the approval digest content (`_approval`), Receiver anti-rollback, or HMAC.
- Do not offer golden (manifest `version == 0`) for selection.
- Firmware version comes only from the manifest row. Do not accept a user-typed version in interactive mode.
- stdout: ASCII only. No `\r`, ANSI codes, or bar.
- Legacy CLI: existing tests in `tests/unit/test_sender_cli.py` and `test_sender_discovery.py` pass unchanged.
- Log file: `logs/fota/<UTC %Y%m%dT%H%M%SZ>-upload.log`, level DEBUG, same line format as stdout. `logs/` must be git-ignored. Run `git check-ignore -q logs/fota/x.log`; if it fails, add `/logs/` to `.gitignore`.

## Observability gaps (print once at start of every transfer; extend existing `NOTE`)

`NOTE` in `tools/sender_transfer.py:34` stays the single source. Extend its text with these facts. The Receiver and Bootloader FSM states are not reported. The moment the Gateway transmits INSTALL over LoRa is not reported; `STAGE wait-result` means INSTALL was sent and the result is pending. Retry *reasons* are not reported; only cumulative retries and `retry_delta` are.

## Review Focus

1. Operator types a non-number, `0`, or an out-of-range index. Refuse with a clear message, exit 1, and open no UART.
2. Operator answers anything except exact `yes`, or stdin hits EOF (piped/no TTY). Print `RESULT: CANCELLED`, exit 1, and write no `S` frame.
3. A HEX in `artifacts/fota/` was edited after `mise run build`. `verified_artifacts` raises `artifact mismatch`, and the run stops before Gateway access.
4. The Gateway reports `PENDING` at the pre-confirm handshake. Refuse before asking for confirmation and point to `recover`. The operator must not confirm an install that cannot start.
5. Stdout must stay parseable. Every line is ASCII. Without `--debug` there are no `RX GET`/`TX D` lines. The log file always has them.

Each line has a test in Task 2.

---

### Task 1: Additive telemetry fields in `sender_transfer.py`

**Files:**
- Modify: `tools/sender_transfer.py` (`NOTE`, `_Trace.line`, `_Trace._get`, `_page`)
- Test: `tests/unit/test_sender_progress.py`

**Interfaces:**
- Produces (unchanged signature): `transfer(uart, firmware, chunk_size, emit, *, recover=False) -> bool`.
- Produces: module constant `UART_KINDS = frozenset({"S", "R", "D", "GET", "HEARTBEAT"})`. `_Trace.line` appends `link=uart` for these, `link=gateway` for `ERROR`, `link=lora` otherwise. It also appends `stage=<p.stage>`. Change the signature to `line(self, direction: str, kind: str, p: _Progress, detail: str = "")` and update its three callers.
- `_Trace._get` adds `fragment=<(offset % page_bytes)//chunk + 1>/<page_bytes//chunk>` after `page=`.
- The `_page` emit line keeps its prefix `durable_bytes={d} retries={r}` (legacy tests match it). It appends `pages={ceil(d/page_bytes)}/{page_count} percent={d*100/size:.1f} eta_s={(size-d)/rate:.0f}`. `_page` gains a `page_bytes: int` parameter, or takes `image`. Pass `trace.image` from `transfer`.

- [ ] **Step 1: Write failing tests** in `test_sender_progress.py`, reusing `GOOD_RUN`/`ScriptedUart`/`FIRMWARE` (700 B, page 512, chunk 128):
  - `test_get_trace_reports_fragment_and_uart_link`: the line for `GET 00000002 00000200 00000080` contains `page=2/2 fragment=1/4` and `link=uart`.
  - `test_page_reports_percent_pages_and_eta`: output contains `durable_bytes=512 retries=1 ack_ms=60` and `pages=1/2 percent=73.1`, and matches `eta_s=\d+`.
  - `test_lora_frames_are_tagged`: the `RX PAGE`, `RX START`, and `RX VERIFIED` trace lines contain `link=lora`; `TX D` contains `link=uart`.
  - `test_note_names_observability_gaps`: `NOTE` contains `Receiver and Bootloader FSM state are not reported`.
- [ ] **Step 2:** `uv run --locked --no-sync pytest tests/unit/test_sender_progress.py -q`. Expect the 4 new tests FAIL on missing substrings.
- [ ] **Step 3:** Implement as in Interfaces. Change only appended text, and no control flow.
- [ ] **Step 4:** Run `uv run --locked --no-sync pytest tests/unit/test_sender_progress.py tests/unit/test_sender_cli.py -q`. All pass, including `test_native_faults` (`durable_bytes=5 retries=1`).
- [ ] **Step 5:** Commit `feat(sender): tag trace link and report fragment, percent and ETA`.

### Task 2: Interactive upload mode in `tools/sender.py`

**Files:**
- Modify: `tools/sender.py`, `tach.toml` (add `"tools.fota_hil"` to `tools.sender` `depends_on`), `mise.toml`, `.gitignore` (only if needed), `README.md` (3 lines under the existing sender usage block)
- Create: `tests/unit/test_sender_interactive.py`

**Interfaces:**
- Consumes: `verified_artifacts(folder: Path) -> tuple[dict[str, Any], str]` from `tools.fota_hil`; `ARTIFACTS` from `tools.firmware.artifacts`; `transfer` (Task 1).
- Refactor `_run` lines 134-142 into two helpers with no behavior change. `_run` then uses both:
  - `_context() -> tuple[Contract, Mapping[DeviceRole, EnrolledDevice], int]`. It returns contract, registry and chunk.
  - `_validated(path: Path, version: int, operation: str, contract: Contract, registry: Mapping[DeviceRole, EnrolledDevice]) -> tuple[ValidatedFirmware, str]`. It returns firmware and approval digest.
- New: `_candidates(manifest: dict[str, Any], folder: Path) -> list[tuple[int, Path]]` returns `(row["version"], folder / row["files"]["hex"]["file"])` for rows with `version > 0`, sorted by version.
- New: `_upload(log: logging.Logger, ask: Callable[[str], str], image: str | None, folder: Path = ARTIFACTS) -> bool`. Flow, in this order:
  1. `manifest, manifest_sha = verified_artifacts(folder)`. Log `Artifacts verified manifest_sha256=...`.
  2. Without `image`, log the menu: `  1) receiver-v1.hex version=1`, ... Then `ask("Select firmware [1-N]: ")`. With `image`, match it against candidate file names, or raise `ValueError("image not in manifest: ...")`.
  3. Log `Firmware selected: <name> version=<v>`, then `_validated(path, v, "send", ...)`, then log `Firmware validation PASS size= pages= crc32= sha256=` and `approval=<digest>`.
  4. Gateway check: same as `_physical(gateway, None, ...)`, but `_upload` must refuse PENDING and BUSY before the confirm prompt. Add a keyword `require_ready: bool = False` to `_physical`. With `firmware is None and require_ready`, it raises `ValueError` on any readiness other than `READY`, reusing the existing BUSY/PENDING messages. Doctor keeps `require_ready=False`.
  5. `ask(f"Install version {v} ({name}) on the enrolled Receiver? Type yes: ")`. Only `"yes"` proceeds. Anything else, or `EOFError`, logs `RESULT: CANCELLED` and returns False.
  6. `ok = _physical(gateway, firmware, chunk, emit)`, where `emit` is `log.debug` for lines starting with `t=` and `log.info` otherwise. Log `RESULT: SUCCESS` on success; on failure, log `RESULT: FAILURE` with `log.error`.
- New: `_logger(debug: bool, log_dir: Path) -> tuple[logging.Logger, Path]`. Logger name `fota.upload`. It clears old handlers and sets `propagate=False`. A `StreamHandler(sys.stdout)` uses level INFO, or DEBUG with `--debug`. A `FileHandler(encoding="ascii", errors="replace")` uses level DEBUG. Formatter format: `[MM:SS.mmm] LEVEL msg`, with elapsed time measured from when `_logger` was called and the level name padded to 5 (`f"[{m:02d}:{s:06.3f}] {record.levelname:<5} {msg}"`).
- CLI: set `required=False` on the subparsers. Add top-level `--debug` and `--image NAME`. With no subcommand, `main` runs `_upload(*_logger(args.debug, ROOT / "logs/fota")...)` with `ask=input`. Using `--debug`/`--image` together with a subcommand gives `parser.error("--debug and --image apply only to interactive upload")`. Interactive exceptions are caught the same way as in `main`, plus `PermissionError`; they are logged with `log.error(f"sender: {exc}")` and give exit 1.
- `mise.toml`: `[tasks.upload]` with description `"Select a Receiver image, confirm once, and run FOTA (pass --image NAME, --debug)"` and `run = "uv run --locked --no-sync python -u -m tools.sender"`. Verify that trailing args forward: `mise run upload --help` shows `--image`.

Test setup (shared fixture in the new test file): copy the pattern from `test_sender_discovery.py:41-44`. Set `port_for` to `/dev/null` and `port_unowned` to `True`. Replace `GatewayUart` with `lambda *_: ScriptedUart(frames)` (import `ScriptedUart` from `tests/unit/test_sender_progress.py` or move it to `tests/unit/conftest.py`). Build a temp artifact folder holding `receiver-v1.hex` = `SPARSE` from `test_sender_cli.py` and `golden.hex`. Its `manifest.json` has `schema_version=MANIFEST_SCHEMA`, `boot`/`sender` rows with `"files": {}`, and applications `"0"` (golden, version 0) and `"1"` (version 1) with real sha256 values. Scripted frames for a 5-byte v1 image: `GET 00000001 00000000 00000005`, `STAGE starting`, `START 00000011`, `PAGE 00000005 00000000 0000003C`, `STAGE wait-result 00000011`, `VERIFIED 00000011 00000005 00000001 <crc32>`. `ask` is a list-pop fake that records its prompts. Logger: `_logger(debug, tmp_path)`.

- [ ] **Step 1: Write failing tests**:
  - `test_menu_offers_receiver_images_without_golden`: stdout has `1) receiver-v1.hex version=1` and no `golden`.
  - `test_one_selection_one_confirmation_installs`: answers `["1", "yes"]` give True. `ask` is called exactly twice. stdout has `Firmware validation PASS`, `approval=`, `installation verified session=00000011` and `RESULT: SUCCESS`. The UART recorded one `S` with version `00000001`.
  - `test_debug_controls_stdout_not_log_file`: without debug, stdout lacks `RX GET` and the log file contains `RX GET` and `link=uart`. With `debug=True`, stdout contains `RX GET`.
  - `test_stdout_is_plain_ascii`: `out.isascii()`, and no `\r` or `\x1b`. Every line matches `^\[\d{2}:\d{2}\.\d{3}\] (DEBUG|INFO |ERROR) ` or is a menu line.
  - `test_declined_or_eof_confirmation_never_transfers` (parametrize `"no"` and `EOFError`): returns False, logs `RESULT: CANCELLED`, and no `S` written.
  - `test_invalid_selection_refused_before_gateway` (parametrize `"x"`, `"0"`, `"9"`): raises `ValueError`, and `GatewayUart` is never constructed.
  - `test_tampered_hex_refused_before_gateway`: append a byte to `receiver-v1.hex`. Expect `ValueError` matching `artifact mismatch`, and no UART.
  - `test_pending_gateway_refused_before_confirmation`: the handshake returns `PENDING`. Expect `ValueError` matching `pending install`, and `ask` called once (selection only).
  - `test_image_option_skips_menu`: `image="receiver-v1.hex"` with answers `["yes"]` succeeds. `image="golden.hex"` raises `image not in manifest`.
  - `test_failure_reports_stage`: frames end with `ERROR page timeout 00000003`. Expect False, stdout has `Gateway error: page timeout retries=3 last_confirmed=` and `RESULT: FAILURE`.
- [ ] **Step 2:** `uv run --locked --no-sync pytest tests/unit/test_sender_interactive.py -q`. Expect FAIL (`_upload` missing).
- [ ] **Step 3:** Implement per Interfaces. Then edit `tach.toml`, `mise.toml`, `.gitignore` (if needed) and README.
- [ ] **Step 4:** `uv run --locked --no-sync pytest tests/unit -q -k sender` passes. `uv run --locked --no-sync python -u -m tools.sender send /dev/null --version 1` behaves as before (still the legacy path).
- [ ] **Step 5:** Commit `feat(sender): interactive one-confirmation FOTA upload with file logging`.

### Task 3: Full gate

- [ ] `mise run check` passes (lint: ruff, mypy --strict, tach; tests: host C++ + pytest). Fix any findings in the touched files only.
- [ ] Commit any gate fixes.
- [ ] Report: host tests only. Physical upload is **not executed**. Running `mise run upload` against the enrolled pair transmits RF and installs firmware, so it needs explicit user authorization (CLAUDE.md hardware safety).

## Verification

- `uv run --locked --no-sync pytest tests/unit/test_sender_progress.py tests/unit/test_sender_interactive.py tests/unit/test_sender_cli.py tests/unit/test_sender_discovery.py -q`
- `mise run check`
- Manual, offline: `echo 9 | uv run python -u -m tools.sender` shows the menu, refuses the selection, exits 1 and opens no UART.
- Hardware (only after user authorization): `sg dialout -c 'mise run upload --debug'`, then confirm the log file in `logs/fota/` ends with `RESULT: SUCCESS`.
