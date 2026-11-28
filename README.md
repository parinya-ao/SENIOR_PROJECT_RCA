# AVR128DA28 FOTA over LoRa

A Sender transfers a firmware image over LoRa to a Receiver, which stages it on an SD card,
verifies it with HMAC and installs it from a bootloader. Both roles run on the AVR128DA28
with an RFM95W/SX127x radio. One Stop-and-Wait protocol, one bootloader, three PlatformIO
environments: `sender`, `receiver`, `receiver_boot`.

Start with [FOTA architecture](docs/FOTA_ARCHITECTURE.md), the [source map](src/README.md)
and the [final verification report](docs/verification/final-report.md). Project rules for
agents are in [AGENTS.md](AGENTS.md).

## Tasks

Everything runs through `mise`; versions are pinned in `mise.toml`.

| Task | Does |
|---|---|
| `mise run generate` | Write `generated/` from `config/` (`-- --check` only verifies) |
| `mise run build` | Build Golden, Receiver v1..N, Sender images and the bootloader |
| `mise run lint` | Ruff, ruff format, mypy --strict, clang-format, tach and static analysis |
| `mise run test` | Host C++ tests (ASan/UBSan) and pytest |
| `mise run check` | Whole offline gate, writes `artifacts/quality/report.json` |
| `mise run debug sender\|receiver` | Read-only UPDI serial monitor |

## Safety

Nothing here flashes, changes fuses, writes EEPROM or USERROW, provisions keys, formats SD
cards or transmits RF without explicit authorization. `upload_command` is refused in
`platformio.ini`. Hardware-in-the-loop runs go through `python -m tools fota hil` with an
approval digest and identity checks.

## Configuration

`config/config.toml` and `config/constraint.toml` are generated exports from the upstream
reference at `../POC_protocol_FOTA`. Change them there and re-export; never edit them here.
