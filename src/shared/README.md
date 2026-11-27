# Shared firmware modules

Both physical roles use the shared protocol, radio setup, and diagnostic code.

| Path | Role |
|---|---|
| `arq/` | Frame codec, command parser, selected transaction direction, raw radio setup, and diagnostics |
| `radio_protocol/` | SSOT DATA/ACK/NACK transport and codec, plus the separate Tracker packet codec |
| `protocol/interactive_command.h` | Bounded interactive console input |
| `diagnostics/` | Bounded events, role logging, and the MVP and reverse-raw profiles |
| `hello_config.h`, `status_leds.h` | Hello settings and status indicators |

The addressed SX127x adapter is in [stable_lib/lora](../../stable_lib/lora).
The platform entry point is selected by physical role. Reverse ARQ selects
the opposite transaction direction through its explicit source filters.

Both protocols use RadioLib and the same physical SX127x class of radio, but
their packet layouts and state machines are intentionally distinct. See the
[ACK/NACK analysis](../../docs/testing/LORA_ACK_NACK.md) and the
[stable_lib inventory](../../stable_lib/README.md).
