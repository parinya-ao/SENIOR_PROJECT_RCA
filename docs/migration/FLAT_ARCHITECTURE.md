# Flat C++ library migration

**PARTIAL.** The migration is implemented. The compile-only AVR matrix and
focused host checks pass. The official build, full host suite, and quality
gates still have the blockers recorded below.

## Source ownership

```text
src/
  sender/appcode/          Gateway, reliable sender, and physical role entry
  receiver/appcode/        Reliable receiver and physical role entry
  receiver/bootloader/     Standalone AVR handoff fixture
  shared/
    arq/                   Framing, commands, transactions, radio, and diagnostics
    diagnostics/           MVP, reverse raw, event queue, and role logging
    radio_protocol/        Addressed SSOT and separate Tracker packet codecs
    protocol/              Interactive command decoder
    hello_config.h
    status_leds.h
stable_lib/
  avr128da28/              ADC, routing, provisioning, RTC, and device primitives
  core/                    Byte codec, checked ranges, and ring buffer
  debug/
  gnss/
  logger/
  lora/                    LoRa API, implementation, and RadioHead header
  printf/
  storage/                 Raw sectors, SD storage template, and SD utilities
  task/                    Scheduler and vendored pt/ headers
  time/                    RTC-backed sleep and wall-clock utilities
  updi_uart/               Adapter for the pinned vendor UART
```

```mermaid
flowchart LR
  Entry[Sender or Receiver entry] --> App[Selected application]
  App --> SSOT[Addressed SSOT and Tracker codecs]
  App --> ARQ[ARQ direction and radio setup]
  App --> Diag[MVP, reverse raw, and logging]
  SSOT --> LoRa[LoRa and RadioHead header]
  SSOT --> Core[Core byte codec]
  LoRa --> RL[RadioLib]
  ARQ --> RL
  Diag --> RL
  ARQ --> UART[UPDI UART adapter]
  Diag --> UART
  UART --> Vendor[Pinned upditerm source]
  App --> Task[Task scheduler]
  Task --> Time[Sleep and wall clock]
  Time --> AVR[AVR128DA28 and RTC]
```

| Measured from the before and after trees | Before `f9e0261` | After |
|---|---:|---:|
| Immediate `stable_lib/` directories | 23 | 11 |
| Files under `stable_lib/` | 102 | 51 |
| Files under `src/` | 41 | 71 |
| Total files across those trees | 143 | 122 |
| C/C++ sources and headers across those trees | 116 | 106 |
| Role-bearing PlatformIO profiles | 19 | 19 |

## Moves and removals

- `stable_lib/lora` owns the existing `LoRa` class and four-byte RadioHead
  header codec. The standalone include and linked recovery fixture use the
  library and its radio dependencies directly.
- `iw_avr128da28` and `iw_core` became `avr128da28` and `core`. Raw sectors,
  templated SD storage, and SD file helpers are grouped in `storage` under
  their original headers. Sleep and calendar conversion are grouped in `time`.
- ARQ framing, command parsing, both transaction directions, and diagnostics
  now live in `src/shared/arq`. A profile compiles its physical role entry and
  selects one transaction direction. The reverse ARQ profiles select the
  opposite transaction direction with the physical board role preserved.
- `src/shared/radio_protocol` owns addressed SSOT and the separate Tracker
  packet format. Hello settings, status indicators, role logging, MVP, and
  reverse raw all have shared application owners. The two MVP and two
  reverse-raw profiles select their own application sources.
- The ARQ generator now emits `src/shared/arq/board_ssot.cpp`. Its bytes match
  the former C source. ARQ and reverse raw both select it explicitly, and
  `include/generated/board_ssot.h` still provides C linkage. The fingerprint
  excludes the generated implementation at its new path.
- UPDI UART compiles the existing pinned vendor C source through one C++
  adapter. It exports the same five C symbols. `legacy_sender`,
  `legacy_receiver`, `mcurses`, and FOTA-specific `Debug.h` were removed.
  The GPIO fixture now exercises the active Tracker receiver. `debug.h`
  remains the active debug API.
- Gateway profile generation writes `generated/radio_915_profile.py` locally.
  The external mainboard fixture is read-only and uses an explicitly supplied
  `LORA_GATEWAY_INTEGRATION_ROOT`. The one goal policy is
  `automation/goal_policy.toml`. The PlatformIO bootstrap entry points share
  the bundled installer, with the repository and `tools/` as their respective
  temporary-directory defaults.

The RTC source came from `iwing-tracker` commit `586b3eb`,
`device-lora_dev/lib/iw_avr128da28/src/sleep.cpp`. Its bounded readiness poll,
32 kHz oscillator, 32,768-cycle PIT, IRQ handling, and power-down sequence
were retained. `WriteSleepControl`, `SaveAndDisableInterrupts`,
`RestoreInterruptState`, and `ResetWatchdog` came from the donor's
`src/device.cpp` in the same library. The new `device.cpp` owns the sole
`nop` then `sts` sleep-control write. The donor remained clean.

## Verification

| Command or check | Exit | Result |
|---|---:|---|
| Standalone `g++ -std=c++17 -Wall -Wextra -Werror -fsyntax-only -Itests/radio_stub -Istable_lib/lora -x c++ -` on `#include <lora.h>` | 1 → 0 | Reproduced the missing forwarding include and verified the isolated library |
| LoRa header, wrapper, recovery, pinned RadioLib HAL, and SSOT fixtures | 0 | 19 tests passed after the LoRa move |
| Gateway I²C, scheduler restart, host DATA/ACK, and SD fixture | 0 | 9 tests passed before and after the low-level moves |
| ARQ adapter, core and reverse vectors, SSOT, role logging, diagnostics, and profile fixtures | 0 | 13 focused tests passed before the application move and 35 passed in the broader post-move set |
| Final focused `uv run --locked --no-sync python -m unittest -q` selection | 0 | 66 tests passed, including transport, RadioLib HAL, scheduler, SD, UART, GPIO, profile selection, and repository isolation |
| Standalone AVR RTC and time fixture with AVR-GCC 7.3.0 | 1 → 0 | Before linking reported missing RTC and device functions. After linking used 4,834 B Flash and 115 B static SRAM with zero warnings. Disassembly contains `nop` then `sts 0x0050` |
| AVR-GCC compile and `avr-nm -g --defined-only` on UPDI UART | 0 | C baseline and C++ adapter export identical C symbols |
| `uv run --locked --no-sync python tools/validate_repo_isolation.py` | 0 | Repository isolation passed |
| `git diff --check` | 0 | No whitespace errors |
| `python get-platformio.py --help` and `python tools/bootstrap/get-platformio.py --help` | 0 | Identical installer help |
| `uv run --locked --no-sync python -m unittest discover -s tests -q` | 1 | 173 results, 108 passed, 1 failed, 64 errors including discovery errors. The clean `f9e0261` snapshot produced the same failing and erroring tests |
| `mise run lint:python` | 1 | Existing Ruff findings, eight files flagged by formatting, and 26 MyPy errors in 15 files. Lockfile and lint settings are preserved |
| `bash scripts/quality/check_cpp.sh` | 1 | Formatting, host compilation database, Clang-Tidy, Clang Static Analyzer, IWYU, clang-doc, and jscpd passed. Lizard, Doxygen, official AVR checks, and the full host gate remain red |
| `uv run --locked --no-sync python tools/config/generate_lora_config.py --check` | 1 | BLOCKED at import of `tools.device_detection.flash_layout` |
| `uv run --locked --no-sync python tools/receiver_boot.py <new-directory>` | 1 | CLI blocked by the missing `hardware_registry` module. Its offline fixture helper built a 48-byte image at `[0x0000, 0x0030)` and passed six reset-vector traces in isolation |

The current checkout lacks `tools/device_detection/flash_layout.py`,
`tools/device_detection/hardware_registry.py`, `config/lora_system.json`,
and `config/current_hardware.json`. Import and fixture failures limit host
collection and block the documented AVR build and provenance checks. The
[historical regression matrix](../testing/REGRESSION_MATRIX.md) recorded 433
passing tests and one skip with its prerequisites available.

The C++ gate used Clang 22.1.8 and IWYU 0.26 with local toolchain paths for
Clang's resource headers and GCC 13's C++ installation. The main scope passed
22 Clang-Tidy and clang-doc invocations and 65 Analyzer and IWYU invocations.
Lizard still reports the same five out-of-budget functions as the clean
snapshot. Doxygen reports the same 18 documentation diagnostics.

The standalone handoff helper test supplied an import guard that raises on
any hardware registry access. The fixture accepted reset bytes `52 C0 00 00`
and reached `0x5800`. Blank Flash and the four altered vectors parked. Active
BOOT/APPCODE installation and physical RF were **NOT RUN**.

## AVR images

The documented build command ran in the worktree and exited 1. Each profile
stopped at the missing `flash_layout` import in the pre-build validation.

```sh
pio run -e sender -e sender_hello -e receiver -e sender_hello_spi -e sender_hello_5dbm \
  -e receiver_5dbm -e receiver_spi -e sender_mvp -e receiver_mvp -e sender_arq \
  -e receiver_arq -e sender_arq_test -e receiver_arq_test -e sender_arq_radio_only \
  -e receiver_arq_radio_only -e sender_reverse_raw -e sender_arq_radio_only_reverse \
  -e receiver_arq_radio_only_reverse -e receiver_reverse_raw
```

The same profile list with `pio run -d <scratch-copy> -j 8` passed 19 of 19
with zero compiler warnings. The scratch copy used the checked-in generated
headers and linker layout, the existing role and strict compiler options,
and test-only 64-character identities. It omitted the unavailable manifest
validation. The normal pre-build script in the worktree still validates
those inputs.

All 19 scratch images had one Arduino `main` and one physical role entry.
Linker maps selected the expected ARQ direction, including both reverse
variants, and contained no BOOT handoff objects. Disassembly contained zero
`spm` instructions. ELF load ranges and Intel HEX addresses agreed, with
each image starting at `0x0000` and ending below `0x1FC00`.

The figures below are bytes. Parentheses show differences from the
[historical matrix](../testing/REGRESSION_MATRIX.md). Static SRAM excludes
runtime stack usage.

| Profile | Flash (delta) | Static SRAM (delta) | Exclusive Flash end |
|---|---:|---:|---:|
| `sender` | 44,894 (+6,100) | 9,687 (+2,608) | `0xAF5E` |
| `sender_hello` | 37,616 (+856) | 4,248 (+239) | `0x92F0` |
| `receiver` | 38,976 (+3,188) | 4,729 (+880) | `0x9840` |
| `sender_hello_spi` | 31,632 (+152) | 3,615 (+133) | `0x7B90` |
| `sender_hello_5dbm` | 37,618 (+856) | 4,248 (+239) | `0x92F2` |
| `receiver_5dbm` | 38,978 (+3,188) | 4,729 (+880) | `0x9842` |
| `receiver_spi` | 31,542 (+14) | 3,600 (+122) | `0x7B36` |
| `sender_mvp` | 31,016 (+6) | 1,360 (+0) | `0x7928` |
| `receiver_mvp` | 31,572 (+16) | 1,392 (+0) | `0x7B54` |
| `sender_arq` | 37,024 (-4) | 5,202 (+0) | `0x90A0` |
| `receiver_arq` | 35,768 (-4) | 5,046 (+0) | `0x8BB8` |
| `sender_arq_test` | 37,024 (-4) | 5,202 (+0) | `0x90A0` |
| `receiver_arq_test` | 36,824 (-8) | 5,074 (+0) | `0x8FD8` |
| `sender_arq_radio_only` | 37,064 (-4) | 5,214 (+0) | `0x90C8` |
| `receiver_arq_radio_only` | 37,206 (-8) | 5,118 (+0) | `0x9156` |
| `sender_reverse_raw` | 31,856 (+18) | 4,646 (+0) | `0x7C70` |
| `sender_arq_radio_only_reverse` | 36,790 (-8) | 5,098 (+0) | `0x8FB6` |
| `receiver_arq_radio_only_reverse` | 37,476 (-4) | 5,232 (+0) | `0x9264` |
| `receiver_reverse_raw` | 30,964 (+12) | 4,443 (+0) | `0x78F4` |

Seven profiles also compiled from the clean `f9e0261` snapshot with the
same test identities and an equivalent C++ `_Bool` shim for its vendor header.
The scratch baseline built with zero warnings. This comparison controls for
the source changes between the older published matrix and `f9e0261`.

| Profile | Flash before → after (delta) | Static SRAM before → after (delta) |
|---|---:|---:|
| `sender` | 44,830 → 44,894 (+64) | 9,683 → 9,687 (+4) |
| `sender_hello` | 37,616 → 37,616 (+0) | 4,248 → 4,248 (+0) |
| `receiver` | 38,976 → 38,976 (+0) | 4,729 → 4,729 (+0) |
| `sender_arq` | 37,028 → 37,024 (-4) | 5,202 → 5,202 (+0) |
| `receiver_arq` | 35,772 → 35,768 (-4) | 5,046 → 5,046 (+0) |
| `sender_reverse_raw` | 31,838 → 31,856 (+18) | 4,646 → 4,646 (+0) |
| `receiver_reverse_raw` | 30,952 → 30,964 (+12) | 4,443 → 4,443 (+0) |
