# Firmware source map

| Path | Responsibility |
|---|---|
| `sender/` | Sender entry point, FSM, runner and EEPROM transaction store |
| `receiver/app/` | Receiver application entry point, FSM and runner |
| `receiver/bootloader/` | BOOT: verifies staged and Golden images, installs, hands off |
| `shared/fota/` | Packets, control messages, HMAC, journal, slot records, model, policy |
| `shared/debug/` | Bounded non-blocking logging |

Hardware drivers live in [stable_lib](../stable_lib/README.md). The architecture, build
inputs and gate are described in [FOTA architecture](../docs/FOTA_ARCHITECTURE.md).
Values from the generated contract (`generated/*.h`) are the only source of protocol, memory
layout and pin numbers; do not hand-copy them.
