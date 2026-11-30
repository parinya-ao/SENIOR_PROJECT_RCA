# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

AVR128DA28 FOTA over LoRa: a Sender sends a firmware image to a Receiver, which stages it on an SD card, verifies it with HMAC and installs it from a bootloader. Three PlatformIO environments only: `sender`, `receiver`, `receiver_boot`. Versions and A/B behavior are build inputs (`FOTA_VERSION`, `FOTA_BEHAVIOR`), never new environments.

## Commands

Everything goes through `mise` (tool versions pinned in `mise.toml`; Python 3.14, uv `--locked`).

- `mise run generate` writes `generated/` from `config/`; add `-- --check` to verify only.
- `mise run lint`: ruff, ruff format, `mypy --strict`, clang-format, tach, static analysis.
- `mise run test`: host C++ tests (ASan/UBSan) plus pytest. One Python test: `uv run --locked --no-sync pytest tests/unit/<file>.py -k <name>`.
- `mise run check` is the complete offline gate and never touches hardware. Run it before calling work done.
- `mise run build` builds and publishes the verified image set. `mise run debug sender|receiver` is a read-only UPDI serial monitor.
- `mise run hil ...` is the hardware bench (doctor, plan, monitor, list, provision).

## Architecture rules

- `tach.toml` enforces layering: `tools.core` ← `contract` ← `generation` ← `firmware` ← `build`; `device_detection` sits on `firmware`. Keep adapters (`tools/adapters`) at the edge and business policy free of infrastructure.
- Firmware sources: `src/sender`, `src/receiver/{app,bootloader}`, `src/shared/{fota,debug}`. Hardware drivers are in `stable_lib/` (PlatformIO `lib_dir`); vendored FatFs and SHA-256 are in `third_party/libraries/` (`lib_extra_dirs`, each with `UPSTREAM.toml`, license and patches). Never link two owners of the same symbol.
- Firmware builds with `-Werror` and the `-Wall -Wextra -Wconversion -Wshadow ...` set, `-fno-exceptions -fno-rtti`, C++17. No heap, recursion or large stack buffers.

## Single source of truth

- `config/config.toml` and `config/constraint.toml` are generated exports from the upstream reference `../POC_protocol_FOTA`. Change them there and re-export; do not hand-edit them here.
- `generated/` (board_config.h, fota_memory_layout.h, protocol_constants.h, platformio.ini) is output. Change the source config, run `mise run generate`, and keep `generate --check` clean. Both Receiver roles consume `generated/fota_memory_layout.h`; do not add hand-maintained copies of shared values or memory layouts.

## FOTA behavior changes

- The reference `../POC_protocol_FOTA` is authoritative, not existing RCA behavior. Inspect its source, config, tests and TLA+ spec first. Order: reference requirement → TLA+ (only if abstract behavior changes) → Python → Python verification → C++ → differential verification → AVR build → authorized hardware verification. If the reference is already correct, fix only the C++.
- RCA is authoritative only for its HMAC authentication and key derivation. Sync and verify cross-language crypto vectors before dependent changes. Version never replaces HMAC verification; keep session replay protection and journal generation counters.
- Anti-rollback is `[fota.policy] anti_rollback`: a normal install is fresh only if its `firmware_version` exceeds the active image's (read from the journal's active HEADER). Golden recovery resets the active version to 0, so older images are accepted again afterwards; closing that needs new persistent state, so report it rather than building it silently.
- Follow the reference's SD partitions, EEPROM version 3 journal, RawLayout, GOLDEN.HDR location and recovery semantics. Do not add alternative formats or permanent legacy compatibility.
- Receiver contract: 128 KiB flash, BOOT 24 KiB (48 pages), APPCODE 104 KiB (208 pages), `APP_START` 0x6000, expected BOOTSIZE 0x30, CODESIZE 0x00. Never apply these fuses to other roles, and keep expected configuration separate from actual hardware readback.

## Hardware safety

- Do not flash, change fuses, write EEPROM/USERROW, provision keys, format or raw-write an SD card, or transmit RF without explicit authorization and verified target identity. Keep BOOT, BOD, calibration and factory identity untouched; no chip erase or programming with an unknown erase/write range.
- `upload_command` in `platformio.ini` is blocked on purpose. Physical writes go through the page-scoped `mise run hil` tools, which print an approval digest; rerun with `--apply --approval <digest>` only after the user approves that exact digest.
- `/dev/ttyUSB*` names are transient and do not identify a role. Match each board by its AVR serial against `hardware/enrollment.toml` before using a port. Serial access in sessions started before `usermod -aG dialout` needs `sg dialout -c '<cmd>'`.
- Host tests and simulation never count as physical results. Label host and hardware evidence separately, and never mark an unexecuted check PASS.
