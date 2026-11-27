# Firmware source map

PlatformIO selects a role-specific entry point from platformio.ini. Both entry
points delegate setup and loop to one selected application module. Shared
application code owns transport and diagnostics. Reusable hardware and utility
libraries live in [stable_lib](../stable_lib/README.md).

| Path | Responsibility |
|---|---|
| sender/appcode/main.cpp | Gateway entry point and application selection |
| sender/appcode/gateway | Gateway I2C, host interface, scheduler, and radio transaction |
| sender/appcode/reliable.cpp | Sender half of the SSOT reliable test application |
| receiver/appcode/main.cpp | Tracker entry point and application selection |
| receiver/appcode/reliable.cpp | Receiver payload acceptance and SSOT ACK/NACK response |
| receiver/bootloader/handoff | Standalone offline reset-vector handoff fixture |
| shared/arq | ARQ framing, commands, direction-specific transactions, and radio diagnostics |
| shared/radio_protocol | Addressed SSOT transport and the separate Tracker packet codec |
| shared/protocol | Interactive console command decoding |
| shared/diagnostics | Role logging, event queues, MVP, and reverse-raw applications |

The role entry points can select Gateway, reliable, ARQ, MVP, or reverse-raw
application code through their existing build flags. The reverse diagnostics
intentionally keep the physical board role while selecting the opposite ARQ
transaction source. Their source filters remain explicit in platformio.ini.

## Data and protocol boundaries

The default sender target builds the Gateway application. The sender_hello and
receiver targets build the addressed SSOT DATA/ACK/NACK transaction. The ARQ
targets use a distinct versioned 12-byte frame and portable state machines in
`shared/arq`. The MVP and reverse-raw targets retain their own diagnostic
formats. All variants use the existing SX127x hardware and RadioLib.

See [Sender](sender/README.md), [Receiver](receiver/README.md),
[shared modules](shared/README.md), and the
[Receiver BOOT fixture](receiver/bootloader/README.md).
The detailed [ACK/NACK analysis](../docs/testing/LORA_ACK_NACK.md) records call
paths, frame layouts, state transitions, test evidence, and hardware status.
