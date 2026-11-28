# Repository baseline (2026-11-28)

Measured from a clean `git worktree` of `5bdc3ab` (branch `refactor/canonical-contract`),
so the user's uncommitted `config/` deletions did not affect any number. Python env from
`uv sync --locked`. Pre-existing Python/FOTA tooling baseline at `f25c316` is kept at the end.

| Metric | Before | Method |
|---|---:|---|
| PlatformIO environments | 26 (`debug`, `release`, 24 firmware) | `pio project config --json-output` |
| mise tasks | 16 | `grep -c '^\[tasks' mise.toml` |
| Files in `config/` | 8 (canonical `config.toml`, `constraint.toml` + 6 legacy) | `ls config` |
| C/C++/asm first-party files | 233 | tracked `src include tests stable_lib`, excluding vendored `fatfs/upstream`, `sha256`, `task/pt` |
| C/C++/asm first-party non-blank lines | 23817 | same |
| Python first-party files | 144 | tracked `tools tests scripts` `*.py`, excluding vendored PlatformIO bootstrap |
| Python first-party non-blank lines | 34080 | same |
| Ruff violations | 848 | `ruff check tools tests --statistics` |
| Ruff format differences | 0 (96 files) | `ruff format --check` |
| Mypy errors | 0 (141 files, `strict = true`) | `mypy` |
| Tach | not configured (`tach.toml` absent) | `ls tach.toml` |
| pytest | 561 passed, 6 skipped, 322 subtests, 82.5 s | `pytest -q` |
| FOTA host tests (clang, ASan+UBSan, `-Werror`) | 15 / 15 PASS, 4.8 s | `scripts/quality/fota_tests.sh` |
| Lizard (`-C 15 -L 100 -a 6`, src + first-party stable_lib) | 777 functions, 19 over threshold, avg CCN 4.5 | `lizard` |
| JSCPD (`src`, 8 lines / 70 tokens) | 9 clones, 1.43 % duplicated lines | `jscpd` 5.4.3 |
| Compiler warnings across all 24 firmware builds | 0 | `pio run` output |
| clang-tidy, Clang Static Analyzer, IWYU | NOT RUN at baseline; measured in the static-analysis phase | - |
| Test coverage | NOT MEASURED at baseline | - |

## Firmware environments (all built once, serially, warm cache)

`debug` and `release` are bare base envs: they fail by design (`no radio role`).
`sender_fota` needs `generated/fota_v2_image.bin`, which only the artifact pipeline
(`scripts/quality/fota_build.sh`) produces, so its size comes from the manifest below.

| Env | Flash B | RAM B |
|---|---:|---:|
| sender | 45106 | 9687 |
| receiver | 39152 | 4729 |
| sender_hello / _spi / _5dbm | 37622 / 31648 / 37624 | 4248 / 3615 / 4248 |
| receiver_spi / _5dbm | 31558 / 39154 | 3600 / 4729 |
| sender_mvp / receiver_mvp | 31016 / 31572 | 1360 / 1392 |
| sender_arq / receiver_arq | 37024 / 35768 | 5202 / 5046 |
| sender_arq_test / receiver_arq_test | 37024 / 36824 | 5202 / 5074 |
| sender_arq_radio_only / receiver_arq_radio_only | 37064 / 37206 | 5214 / 5118 |
| sender_arq_radio_only_reverse / receiver_..._reverse | 36790 / 37476 | 5098 / 5232 |
| sender_reverse_raw / receiver_reverse_raw | 31856 / 30964 | 4646 / 4443 |
| receiver_fota | 71084 | 5667 |
| receiver_fota_v2 | 71084 | 5667 |
| receiver_fota_golden | 70982 | 5574 |
| receiver_fota_boot | 21684 | 1073 |

Per-env wall time was 2 to 5 s with a warm cache. Full `fota_build.sh` artifact set: 11.9 s.

## Artifact oracle (`artifacts/fota/manifest.json` from the artifact pipeline)

| Artifact | Flash B | Static RAM B | SHA-256 (prefix) |
|---|---:|---:|---|
| app v0 golden `.bin` | 70982 | 5574 | `3b69c25c0e28` |
| app v1 `.bin` | 71084 | 5667 | `c9a325f06bff` |
| app v2 `.bin` | 71084 | 5667 | `e37ed43a6cd8` |
| sender_fota (gateway v2) `.hex` | 119252 (incl. embedded 71084 image) | 2952 | `917af4af6230` |
| boot `.hex` | 21684 | 1073 | `a68ee82e8528` |

Boot hash equals the earlier baseline. App and gateway hashes differ from the `f25c316`
baseline, because this build ran from a different directory and the build identity is not
path-independent. Treat sizes as the regression oracle and hashes only within one checkout path.

## Contract oracles

`generated/protocol_constants.h`, `generated/fota_memory_layout.h` and `include/generated/*`
were copied before editing. The later phases must keep `protocol_constants.h` and
`fota_memory_layout.h` byte-identical and must keep every pin/PHY value.

## Toolchain

python 3.14.10, uv 0.13.10, clang 23.1.6, PlatformIO Core 6.2.0, atmelmegaavr 1.10.0,
jscpd 5.4.3, conda clang-tools 23.1.6, include-what-you-use 0.27, d2 0.9.0.
`avr-gcc` is the PlatformIO `toolchain-atmelavr` package, not on `PATH`.
Pre-existing gap: `mise run check:ssot` fails (`fota_ssot` wants a deleted `PIN_MAPPING_AUDIT.md`).

## Duplicate configuration authorities

Radio PHY lives in three places (`constraint.toml [radio]`, `radio_915.toml`, generated
`radio_915_config.h`). Pins live only in `radio_915.toml` and the retired `lora_system.toml`.
Two generators (`generate_lora_config.py`, `fota_config.py`) write two PlatformIO layouts
(`lora_platformio.ini`, `fota_platformio.ini`) and two board-header sets.

## Not run at baseline

No hardware, RF, SD, fuse, EEPROM or flash operation was run.

## Earlier tools baseline (`f25c316`)

Tools had 59 files and 20928 SLOC (largest `rf_proof.py`, 3937). Legacy geometry literals:
`receiver_boot.py` (`APP_START=0x5800`, BOOTSIZE 44), `boot_analysis.py:71`, `rf_proof.py:1472`,
`rca/analyze.py:326`, `fota_media.py:8`, `fota_config.py:16`, `fota_hil.py:38-39`.
The 0x5800 layout is the historical raw-MVP diagnostic layout, not the Receiver contract.
