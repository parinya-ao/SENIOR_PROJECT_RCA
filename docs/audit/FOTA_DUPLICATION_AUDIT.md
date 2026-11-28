# FOTA alignment audit — work in progress

Baseline: RCA `8ac3d94`, branch `fota/approved-plan`, clean working tree;
Simulation `c9a6f9a`, branch `main`, existing `.repomixignore` modification preserved.
This is a source-confirmed initial inventory, not a completed architecture audit.
No hardware write or fuse operation has been performed.

| ID / classification | Repository / source | Current vs authoritative behavior | Root cause / impact / severity | Required modification / verification / status |
|---|---|---|---|---|
| F01 GENERATED_DRIFT | RCA `generated/fota_layout/generated/lora_receiver_board.h:6` (ignored artifact) | 16384-byte BOOT vs reference `src/fsm/model.py:13`, APP_START 24576 | Superseded generated path survives; misleading competing contract; high | Removed confirmed obsolete artifact; generator check now rejects extra receiver layout headers. Public CLI regression observed red then green. Fixed locally. |
| F02 CONFIG_DRIFT | RCA `config/config.toml:1`; Simulation `config/config.toml:1` | Independently editable shared protocol definitions | Copied configuration; future wire drift; high | Canonical reference export with fingerprint and stale gate required. OPEN. |
| F03 CONFIG_DRIFT | RCA `tools/config/fota_config.py:178` | Metadata sector adds 417th sector vs Simulation `src/simulation/sd_layout.py:16`, 416 sectors | Alternative storage architecture; reference media incompatibility; critical | Replace metadata sector with FAT32 GOLDEN.HDR and persisted RawLayout, then reference-image interoperability tests. OPEN. |
| F04 SEMANTIC_DUPLICATE | RCA `src/shared/fota/slot_record.cpp:10`; Simulation `src/simulation/persistent.py:39` | RCA journal version 2 vs persistent reference version 3 with 64-byte RawLayout | Independent persistent schema drift; incompatible recovery; critical | Explicit byte codec and full 512-byte bidirectional differential vectors including torn writes. OPEN. |
| F05 LEGACY_DEAD_CODE (required retirement; currently active) | RCA `src/shared/fota/slot_record.cpp:305` | Rejects candidate at or below high_water; reference has no firmware anti-rollback requirement | RCA-only policy; older authenticated image rejected; high | Remove policy and fields with v3 conversion, preserve session replay and generation checks; authenticated downgrade test. OPEN. |
| F06 CONFIG_DRIFT | Simulation `src/simulation/control.py:10`; RCA `src/shared/fota/authentication.cpp:10` | Fixed package/install/status fixture keys vs RCA domain-separated SP800-108 schedule | Fixture credentials used as runtime defaults; authentication incompatibility; critical | Derive through actual KDF, synchronize identity/context and vectors before dependent production changes. OPEN. |
| F07 CONFIG_DRIFT | RCA `src/receiver/bootloader/fota_boot_app.cpp:81`; Simulation `src/fsm/bootloader.py:111` | Unconditional card/storage initialization vs authenticate active Flash and prepare handoff | Infrastructure prerequisite precedes policy decision; valid app cannot boot without card; critical | Lazy required-storage access and reference-derived boot traces, including missing SD. OPEN. |
| F08 LEGACY_DEAD_CODE (required retirement; currently active) | RCA `tools/config/platformio_generate.py:70`; Simulation `src/simulation/storage.py:22` | Embedded Sender .fota_image vs FIRMWARE.BIN and FIRMWARE.HDR | Build-coupled firmware source; cannot select package at runtime; high | Storage-boundary alignment and file validation; physical Sender SD capability remains unestablished. OPEN. |
| F09 INTENTIONAL_DUPLICATE | Simulation `src/crypto/kdf.py:15`; RCA `src/shared/fota/authentication.cpp:43` | Independent Python and C++ SP800-108 implementations | Necessary cross-language verification independence; informational | Preserve implementations; compare known-answer vectors. Existing RCA native authentication suite passes. |

## Executed evidence

- `mise run test:fota`: exit 0, 15 native suites, strict first-party warnings and ASan/UBSan.
- `uv run --locked --no-sync pytest -q tests/test_fota_config.py`: initial exit 1,
  expected `assert 0 == 1` when obsolete layout escaped validation; after fix exit 0, one test.
- Focused Ruff and mypy checks: exit 0.
- `mise run check:ssot`: exit 1, stale/missing `generated/lora_manifest.json`;
  no radio SSOT or radio generator changes were made to conceal this failure.

The obsolete header was ignored, not tracked. Its deletion is local cleanup;
the tracked regression gate prevents future successful checks with that artifact present.
The active app and boot headers are still generated from the same RCA generator;
central cross-repository SSOT consolidation remains OPEN.

Firmware anti-rollback removal intentionally permits authenticated older firmware,
which can reintroduce vulnerabilities fixed by newer firmware. Session replay protection
must remain. No anti-rollback behavior was changed in this initial slice.

---

## Follow-up audit at 3a112bb

# FOTA duplication and compatibility audit

Baseline: RCA `3a112bb` (`fota/approved-plan`), Simulation `5de2fe3`
(`main`). Both worktrees were clean. Inspection uses actual sources, not old
reports. Simulation is the behavioral authority; RCA owns authentication/KDF.

Baseline commands: RCA `mise run test:fota`: 15 native executables passed;
RCA `uv run --locked --no-sync pytest -q`: 507 passed, 6 skipped,
322 subtests passed (73.97 s). Simulation same pytest command: 2478 passed,
8 skipped (87.50 s). No baseline test failures. Skips are not hardware evidence.

| ID | Classification / severity | Repository and source | Current versus authoritative behavior; root cause / impact | Required modification / verification | Status |
|---|---|---|---|---|---|
| F01 | CONFIG_DRIFT / high | RCA `config/config.toml:1`, `tools/config/fota_config.py:160`; Simulation `config/config.toml:1`, `src/fsm/model.py:16` | Independent protocol/policy copies and Python geometry literals can diverge. | Canonical Simulation TOML, reproducible exported configuration, drift and idempotence tests. | OPEN |
| F02 | SEMANTIC_DUPLICATE / high | Simulation `src/simulation/control.py:10`; RCA `src/shared/fota/authentication.cpp:72` | Simulation uses unrelated fixed install/status keys; RCA derives purpose keys from device LE32 + key-version byte. Authenticated envelopes cannot interoperate. | Use existing SP800-108 implementation and native known-answer vectors before storage changes. | IN PROGRESS |
| F03 | CONFIG_DRIFT / critical | RCA `src/shared/fota/slot_record.cpp:10`, `src/shared/fota/journal.cpp:45`; Simulation `src/simulation/persistent.py:42`, `src/simulation/eeprom.py:91` | RCA v2 extension/trailer migration differs from contiguous v3 payload + RawLayout. | Exact v3 encoding, fail-closed journal validation, complete 512-byte differential vectors and torn writes. | OPEN |
| F04 | LEGACY_DEAD_CODE / high | RCA `src/shared/fota/slot_record.cpp:75`, `src/receiver/fota_runner.h`; Simulation `src/simulation/device.py:318` | High-water rejects authenticated older versions despite Simulation session-only replay protection. | Remove firmware floor, retain consumed sessions and generations; older-image and replay tests. | OPEN |
| F05 | CONFIG_DRIFT / critical | RCA `src/receiver/fota_storage.h:9`, `tools/config/fota_config.py:203`; Simulation `src/simulation/sd_layout.py:16`, `src/simulation/storage.py:259` | RCA requires 417 sectors with marker/raw headers; reference has 416 sectors and FAT32 GOLDEN.HDR persisted in EEPROM. | Reference-generated media interoperability, partition and recovery failure tests. | OPEN |
| F06 | CONFIG_DRIFT / high | RCA `src/receiver/bootloader/fota_boot_app.cpp:93`; Simulation `src/fsm/bootloader.py:119` | Unconditional SD readiness blocks valid authenticated active Flash. | Metadata-first boot; require storage only for staging/recovery, absent-SD tests. | OPEN |
| F07 | LEGACY_DEAD_CODE / high | RCA `src/sender/fota_app.cpp:7`, `platformio.ini:sender_fota`; Simulation `src/simulation/storage.py:SenderCard` | Sender is coupled to injected Flash blob instead of FIRMWARE.BIN/HDR storage. Gateway daughterboard SSOT establishes no SD interface. | File storage boundary; report physical adapter blocker without inventing pins. | OPEN |
| F08 | INTENTIONAL_DUPLICATE / informational | RCA `src/{sender,receiver}/fota_*.cpp`; Simulation `src/fsm/*.py` | Independent FSM implementations are required for differential testing. | Preserve both; compare normalized event/action/context traces. | RETAIN |
| F09 | HARDWARE_ADAPTER / informational | RCA `src/receiver/bootloader/fota_boot_app.cpp:35` | Combined AVR erase/program differs from separate Python operations. Safety must be verified, not inferred from host tests. | Inspect NVM implementation, binary bounds, power-loss behavior with authorization. | OPEN |
| F10 | GENERATED_DRIFT / medium | RCA `generated/fota_layout/`, `tools/config/fota_config.py:324` | Current commit already rejects the obsolete third header; two role headers still independently repeat geometry. | Preserve role flags but generate geometry centrally; compiler-selected header and ELF inspection. | PARTLY FIXED BEFORE BASELINE |

Execution order follows the requested vertical slices: baseline and audit;
canonical configuration/export; authentication and Simulation regression;
EEPROM/storage and boot; sender boundary; differential/formal checks;
AVR binaries; documentation and authorized hardware verification.

No Flash, EEPROM, fuse or RF operation is authorized by this software audit.
Actual observations in `config/current_hardware.toml` must remain unchanged.

## Configuration and authentication checkpoint — 2026-11-28

### S — Situation

RCA `3a112bb` and Simulation `5de2fe3` passed their baseline test suites, but
source inspection confirmed incompatible storage and authentication contracts.
An already removed third generated board header is historical drift, not a new
deletion in this checkpoint. Both active role headers still repeated numeric
geometry at this baseline. Baseline test counts appear above.

### T — Task

Establish the canonical configuration export and synchronize RCA authentication
into Simulation before changing production persistence or boot policy. This is
an incremental checkpoint within the larger alignment request.

### A — Action

- F01: **PARTIAL**. Simulation TOML is the single editable shared TOML; production
  consumes a fingerprinted export. Python Flash/EEPROM/SD geometry derives from it.
  Export, edit rejection, repeat-generation and stale checks pass. Existing test
  timing profiles, formal geometry literals, and remaining runtime policy defaults
  still require the later full SSOT audit; global duplication is not claimed zero.
- F02: **FIXED for the executed authentication contract**. Existing Python
  KBKDFHMAC now derives RCA install/status/Golden keys with exact labels and
  identity contexts. Golden signing, raw recovery and installed-Flash checks use
  the Golden domain. Public demo credentials are isolated in `simulation/fixtures.py`.
  The C++ algorithm is unchanged. A native executable compiles actual RCA sources
  and compares 84 outputs across 12 device/key-version contexts with Python.
  Negative tests reject wrong identity, key, label, image, metadata and tag.
- F10: **FIXED for shared Receiver memory definitions**. The generator emits one
  `fota_memory_layout.h`; app/boot board headers reference it while preserving
  their distinct image section settings. Regeneration retains diagnostic board
  SSOT and physical observations. Native compile assertions and AVR ELF load
  inspection validate the 24 KiB/104 KiB split.
- F03–F07 and F09: **OPEN**. No premature journal/SD/boot/Sender rewrite was bundled
  into this checkpoint. F08 remains an intentional independent implementation.
- `AGENTS.md` in both repositories and `docs/FOTA_ARCHITECTURE.md` document the
  implemented boundaries, generation workflow and remaining incompatibilities.

Red/green evidence: missing `Control.from_device_key` first failed three tests;
Golden-key separation first failed its test; missing export CLI first failed;
missing central memory header first failed the generator regression. Each passed
after the corresponding implementation. A campaign run was invalidated by a
missing import during concurrent source editing; its failure is preserved at
`/tmp/fota-static-s_z8hd63/campaign-interrupted-summary.json`. It is not a PASS.

### R — Measured results

| Metric | Before | After | Delta |
|---|---:|---:|---:|
| Manually editable shared TOML copies | 2 | 1 | -1 |
| Numeric Receiver role copies of shared geometry | 2 | 0; one central definition | -2 role copies |
| Global duplicate configuration/code definitions | NOT_MEASURED | NOT_MEASURED | NOT_MEASURED |
| Stale third FOTA layout headers in checkout | 0 | 0 | 0 |
| Tracked production C/C++ source lines under src | 12857 | 12857 | 0 |
| Deleted obsolete tracked files | 0 | 0 | 0 |
| Simulation pytest passed | 2478 | 2492 | +14 |
| RCA pytest passed | 507 | 508 | +1 |
| RCA native executables passed | 15 | 15 | 0 |
| Live cross-language crypto outputs compared | NOT_MEASURED | 84, zero mismatches | NOT_MEASURED |
| Full shared FSM trace mismatches | NOT_MEASURED | NOT_MEASURED | NOT_MEASURED |
| Bootloader Flash bytes | 22158 | 22158 | 0 |
| Receiver v1/v2 Flash bytes | 62864 | 62864 | 0 |
| Bootloader static SRAM bytes | 1019 | 1019 | 0 |
| Receiver v1/v2 static SRAM bytes | 4873 | 4873 | 0 |
| Small safety states generated | NOT_MEASURED | 4635410 | NOT_MEASURED |
| Small safety distinct states, summed per model | NOT_MEASURED | 1263173 | NOT_MEASURED |
| Small safety maximum depth | NOT_MEASURED | 184 | NOT_MEASURED |
| Small safety TLC wall seconds, summed | NOT_MEASURED | 162.21 | NOT_MEASURED |
| TLC witness/mutation configurations | NOT_MEASURED | 75 passed | NOT_MEASURED |
| Witness/mutation generated states | NOT_MEASURED | 4221730 | NOT_MEASURED |
| Witness/mutation distinct states, summed per run | NOT_MEASURED | 1249156 | NOT_MEASURED |
| Witness/mutation TLC wall seconds, summed | NOT_MEASURED | 227.07 | NOT_MEASURED |
| Simulation pytest wall seconds | 87.50 | 139.45 | +51.95 |
| RCA pytest wall seconds | 73.97 | 68.55 | -5.42 |

Runtime deltas include concurrent verification load and are not performance
improvement/regression claims. The separate `mise run test` coverage gate passed
2492 tests, skipped 8, in 124.69 s with 86% total source coverage. The eight skipped
TLC integration cases were separately executed: `mise run tla-trace` passed 8
tests in 77.36 s. Safety checks explore bounded Small models with window 1;
liveness and universal implementation equivalence are not established.

The frozen-source `mise run fota-campaign` rerun exited 0: 50 trials, 44 confirmed,
2 page failures, 2 START timeouts and 2 unknown outcomes, all expected. No reported
safety violations or first divergences across the 15 TCP/reference scenario pairs.
This compares two Python backends, not Python/C++ FSM equivalence.

Static gates: Simulation Ruff passed. An archived clean baseline and current
tree both produced the same 930 normalized mypy diagnostics in 22 files; none
were added or removed. Global Black had 17 baseline files requiring formatting;
changed files were formatted, with remaining unrelated files still failing.
RCA mypy passed 116 files. RCA global Ruff fails; with identical ignore behavior
both archived baseline and current report 1648 diagnostics with no added categories.
Focused changed-file Ruff/mypy checks pass. No rules or tests were disabled.

`mise run test:fota:all` exited 0 with scoped offline status PASS: ten AVR
campaigns, stack extraction, generated contracts, architecture isolation,
ASan/UBSan with actual V1/V2 images, pytest, mypy, FOTA Ruff/format,
clang-format, clang-tidy and Lizard all passed. Its final pytest run passed
508 tests, skipped 6 and passed 322 subtests in 64.85 s. HIL was a dry run only.
The optional repository-wide Ruff check failed; the optional broad C++ check
exited 127 because `clang++` and other preflight tools were unavailable, and also
reported existing support formatting/clone findings. These are not counted as PASS.
The RCA runner reports TLA+ NOT_RUN because RCA has no tracked model; the
Simulation TLA+ executions above supply the actual formal evidence.

Largest individual AVR stack frames: Receiver 924 bytes, bootloader 1133 bytes,
Sender 1005 bytes. These are compiler per-function measurements, not whole-call-path
stack bounds; one Sender frame was not classified static by the compiler.

Expected impact: one editable configuration and executable crypto comparison
reduce maintenance cost and later integration time. Recovery authentication now
preserves domain separation. Fault tolerance/availability still depend on the
open persistence and boot fixes. Latency and financial savings are NOT_MEASURED.
Older authenticated firmware will remain permissible after the requested
anti-rollback removal, potentially reintroducing fixed vulnerabilities.

Review: self-review against the Superpowers reviewer checklist; no subagent tool
is available. This is weaker than an independent review. The full migration is
**SOFTWARE_INCOMPLETE / HARDWARE_BLOCKED**: no serial devices are exposed, no
hardware writes occurred, and actual fuse mismatch is not claimed fixed.
