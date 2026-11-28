# FOTA simplification: final verification report

Branch `refactor/canonical-contract`, baseline `daff03f`/`5bdc3ab` (see [baseline.md](baseline.md)).
Every number below was measured in this checkout unless marked NOT MEASURED or BLOCKED.
Host simulation and offline builds are reported separately from physical hardware.

## Situation

RCA had 26 PlatformIO environments (23 legacy hello/MVP/ARQ/reverse-raw/ESP32), 16 mise
tasks, eight config files, two generators and 848 ruff violations. Only the FOTA chain
mattered, and the working tree did not build: the user had deleted `config/lora_system.toml`
while tools still loaded it.

## Task

Reduce to two hardware roles, one canonical protocol and bootloader, two generated config
files, six mise tasks and one offline gate, while keeping the HMAC authentication contract,
replay protection, journal generation counters and Golden recovery, and adding
firmware-version anti-rollback without new persistent state.

## Action

| Commit | Change |
|---|---|
| `8d3507e` (POC) | Board wiring, radio current limit and anti-rollback in the upstream contract, with tests |
| `005b026` | One canonical contract, three envs, FOTA-only firmware, ESP32 and legacy removed |
| `84e715d` | Tests for version/behavior build inputs, Golden write-once, ELF load rules |
| `bad3ac9` | Receiver rejects non-increasing firmware versions (`policy.h`, `Fresh()`) |
| `e530b4d` | One bounded non-blocking debug pipeline |
| `5908cc6` | Six mise tasks, one CLI |
| `e8fa68a` | Ruff, ruff format, mypy --strict, clang-format clean |
| `d1447e0` | clang-tidy, Clang Static Analyzer, IWYU, Lizard, jscpd, Doxygen, tach, image audit in the gate |
| `cfb382c` | Fault sweep, retry exhaustion, coverage mode, TLA+ gate step |
| this commit | Documentation cleanup and this report |

Commit layout deviates from the plan: contract, envs and legacy removal landed together in
`005b026` because the tree could not build between them.

## Result

| Metric | Before | After |
|---|---:|---:|
| PlatformIO environments | 26 | 3 (`sender`, `receiver`, `receiver_boot`) |
| mise tasks | 16 | 6 |
| Files in `config/` | 8 | 2 (generated exports) |
| C/C++ first-party files / non-blank lines | 233 / 23817 | 103 / 12437 |
| Python first-party files / non-blank lines | 144 / 34080 | 77 / 7162 |
| Ruff violations | 848 | 0 |
| Mypy errors | 0 (141 files) | 0 (75 files, strict) |
| pytest | 561 passed, 6 skipped, 82.5 s | 146 passed, 2.7 s |
| FOTA host tests (ASan/UBSan, `-Werror`) | 15 / 15 | 17 / 17 |
| Lizard functions / over threshold | 777 / 19 | 467 / 4 (allow-listed, reasons in `tools/quality/lizard.allow`) |
| jscpd clones in `src` (8 lines / 70 tokens) | 9 (1.43 %) | 1 |
| clang-tidy, Clang Static Analyzer, IWYU | NOT RUN | 0 findings (14 portable translation units) |
| Compiler warnings, AVR builds | 0 | 0 |
| Tach | not configured | `tach check` passes, module cycles removed |
| TLA+ (upstream `check.sh Small`, five models) | not in gate | PASS, in gate |
| `mise run check` | no single gate | 19 steps, exit 0, about 220 s (175 s is TLA+) |

Firmware size (avr-size, bytes):

| Image | Flash | Static RAM | Baseline |
|---|---:|---:|---|
| Receiver v1 / v2 | 71182 | 5667 | 71084 / 5667 |
| Golden (v0) | 71080 | 5574 | 70982 / 5574 |
| Receiver BOOT | 21692 | 1073 | 21684 / 1073 |
| Sender (own flash, no embedded image) | 48178 | 2952 | not comparable |
| Sender with embedded v2 image | 119360 | 2952 | 119252 / 2952 |

The 98-byte Receiver growth is anti-rollback (about 88) plus the unsigned-safe CRC rewrite
(10). Debug on to off, measured at `e530b4d`: Receiver 71172 / 5667 to 70556 / 4441,
Sender 48164 / 2952 to 47512 / 1804.

Anti-rollback is covered by `policy_test`, by `RollbackIsRejected(2,2)` and `(5,2)` in the
e2e test (an authenticated image with an equal or older version is rejected and Flash is
unchanged), and by the POC reference tests.

Fault matrix (host simulation, e2e test): one drop, duplicate or delay on each of the first
24 packets in each direction (144 full update cycles, all converge), a dead link after 1, 2
and 6 Sender packets (bounded retries exhaust, no reboot, Flash untouched), power cut during
staged page and during install, corrupt stage and corrupt active image, Golden signed with
the normal key, boot without SD, journal power loss at every byte, and debug queue overflow.
Reference-trace replays of the TLA+-derived Sender, Receiver and Boot vectors cover the rest.

C++ coverage (gcc `--coverage` over all 17 host tests, `FOTA_COVERAGE_DIR`):

| File | Lines |
|---|---:|
| `fota_receiver.cpp` | 94.3 % |
| `fota_sender.cpp` | 94.2 % |
| `fota_boot.cpp` | 93.3 % |
| `slot_record.cpp` | 92.1 % |
| `sender_store.cpp` | 90.7 % |
| `control.cpp` / `journal.cpp` | 94.9 % / 93.8 % |
| `authentication.cpp` | 96.4 % |
| `packet.cpp`, `model.cpp`, `debug.cpp` | 100 % |
| All first-party `src/` | 93.6 % of 2016 lines |

Shortfall: the 95 % target is missed for the Receiver, Sender, Boot, slot record, sender
store, control and journal files. Branch-taken percentages (63 to 92 %) are depressed by
compiler-generated exception edges, so they understate real branch coverage; no
`-fno-exceptions` rerun was made because the e2e test uses `throw` for power cuts.
Python `tools/` coverage is 54 % overall. It is low in hardware-adjacent glue
(`adapters/*` 20 to 35 %, `pio_pre/post` 0 %, `quality/analysis.py` 0 %) that runs under
`mise run build` and `mise run check`, not under pytest. Contract, generation, core and
firmware domain code is 69 to 100 %.

## Not done, not run

- **Physical hardware: BLOCKED, not run.** No flash, fuse, EEPROM, USERROW, SD or RF
  operation was performed. FOTA HIL, LED timing and a real update/rollback campaign are
  `NOT_RUN`; `PHYSICAL_RF` is `NOT_RUN`.
- **Worst-case stack: NOT MEASURED.** `-fstack-usage` writes empty `.su` files under the
  project's LTO build, and no non-LTO build was configured.
- **Known security gap:** Golden recovery sets the active version to 0, so older images are
  accepted again after a recovery. Closing it needs persistent state (a high-water counter),
  which was out of scope and not built.
- **Deviation:** no `radio_config.h` is generated; the PHY constants live in
  `generated/protocol_constants.h`. `automatic_gain` and `long_range` were dropped because no
  FOTA code reads them.
- Vendored FatFs, SHA-256 and RadioLib are excluded from format and analysis.
- IWYU suggestions for C++ spellings of C headers (`<cstdint>`) are intentionally ignored;
  the project includes `<stdint.h>`.
- clang-tidy, the analyzer and IWYU run on the 14 host-portable translation units; AVR-only
  units rely on the strict `avr-gcc` build and the linked-image audit.

## Reproduce

```sh
mise run check        # offline gate, writes artifacts/quality/report.json
mise run generate -- --check
FOTA_COVERAGE_DIR=artifacts/quality/coverage mise run test
```
