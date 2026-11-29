# FOTA architecture

Two hardware roles, one protocol, one bootloader.

| Role | PlatformIO env | Source |
|---|---|---|
| Sender (Gateway LoRa AVR) | `sender` | `src/sender/` |
| Receiver application | `receiver` | `src/receiver/app/` |
| Receiver bootloader | `receiver_boot` | `src/receiver/bootloader/` |

Protocol state machines, packets, authentication, EEPROM journal and slot records are shared
in `src/shared/fota/`. Logging is `src/shared/debug/`. Hardware drivers (SX127x, SD, AVR
device primitives, CRC, SHA-256) are in `stable_lib/`.

## One source of truth

```mermaid
flowchart LR
    POC["POC_protocol_FOTA<br/>config.toml + constraint.toml<br/>TLA+ and Python reference"] -->|generate.py --export-rca| CFG["config/<br/>config.toml, constraint.toml<br/>(generated, stamped, do not edit)"]
    CFG --> CONTRACT["tools/contract<br/>frozen dataclasses"]
    CONTRACT --> GEN["tools/generation"]
    GEN --> OUT["generated/<br/>protocol_constants.h<br/>fota_memory_layout.h<br/>board_config.h<br/>platformio.ini"]
    OUT --> FW["sender / receiver / receiver_boot"]
```

`config/` holds exactly two files, both generated exports from the upstream reference. Each
starts with a four-line header: generator, source SHA-256 and upstream commit. Board pins and
the radio PHY live in `constraint.toml`; the schema rejects unknown keys.
`hardware/enrollment.toml` records physical identity evidence only; it never feeds a build.

`mise run generate` rewrites `generated/`. `mise run generate -- --check` verifies it
read-only, and every build refuses stale generated files.

## Build inputs: version and behavior

`FOTA_VERSION=N` and `FOTA_BEHAVIOR=a|b` are build inputs to the single `receiver` source.
Version 0 is the Golden image. Odd versions blink slowly (behavior a, 2000 ms), even versions
blink fast (behavior b, 200 ms), so every update is visibly different. `mise run build`
builds Golden, versions 1..N and the Sender image that carries each update, then verifies
that the ELF and HEX load the same bytes inside their regions and publishes a manifest. The
header, identity, CRC and HMAC are recomputed for each image; authenticated metadata is never
patched. The Golden artifact is write-once.

## Anti-rollback

`[fota.policy] anti_rollback = true` makes the Receiver reject an update whose
`firmware_version` does not exceed the active image's version. The active version is read from
the journal's active slot header; there is no new persistent state, no high-water counter.
An unreadable active header fails closed. HMAC verification, session replay protection and
journal generation counters are unchanged.

**Known gap.** Golden recovery makes the active version 0, so older images are accepted again
after a recovery. Closing it needs a new persistent counter, which is out of scope.

## Debug

`src/shared/debug/` is the only logging path: one 1024-byte record queue, never blocking,
with a drop counter; calls compile away when `[debug] enabled = false`. `mise run debug
sender|receiver` opens the read-only UPDI serial monitor of the enrolled board.

## Quality gate

`mise run check` runs, sequentially and offline: contract, generate --check, repository
isolation, build, linked-image audit, ruff, ruff format, mypy --strict, clang-format, tach,
clang-tidy, Clang Static Analyzer, IWYU, Lizard, jscpd, Doxygen, host C++ tests
(ASan/UBSan, strict warnings), pytest, and the upstream TLA+ Small profile. It writes
`artifacts/quality/report.json` and never touches hardware. Set `POC_ROOT` when the upstream
checkout is not the sibling `../POC_protocol_FOTA`.

## Standalone Receiver SD lab

Build both 4 MHz variants with
`mise exec -- pio run -d lab/sd_lab -e sd_lab -e sd_lab_direct`.
Both link at `0x0000`. The direct variant is for comparison and the
`sd_lab` variant is the image selected by the bench commands.
The canonical `[peripherals.power]` profile sets LoRa and SD on and GNSS off.
The shared SPI bus stays idle whenever either SPI rail is disabled.

Run `mise run hil -- lab-backup` to verify the original Receiver and obtain
two matching read-only memory snapshots. `mise run hil -- lab-flash` prints
the exact image, page range, and approval digest. After the authorized image
is installed, `mise run hil -- lab-sd probe` runs the read-only Sd2Card
reference, power-cycles the shared rails, then forces a FatFs mount. It
prints the validated FAT sector interval and the digest for the exclusive
`0:/SDTEST.BIN` write.

`mise run hil -- lab-sd write --approval DIGEST` repeats that probe, then
creates the test file, verifies the first 512 bytes after a remount, and runs
10 append trials and the size matrix. The largest logical transfers use
512-byte chunks. After an intentional MCU reset it verifies the full 12,544
bytes read-only. The test file stays on the card. A filename collision stops
the campaign.

`mise run hil -- lab-sd power` exercises the default and independent rail
states. To test missing media, power down the board, remove the card, and
then run `mise run hil -- lab-sd missing`. The `reference-pullup` mode is
a single read-only retry with only the MISO pull-up changed. Capture reports
raw PA4 and PIN1CTRL values because card-detect polarity is unverified.
