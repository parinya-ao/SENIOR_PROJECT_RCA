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
