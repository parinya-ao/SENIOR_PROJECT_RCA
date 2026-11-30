# `stable_lib`

`platformio.ini` sets `lib_dir = stable_lib`. Each library keeps its headers, sources and
`library.json` in one directory.

| Library | Responsibility |
|---|---|
| `avr128da28` | Device primitives: NVM page flow, EEPROM, GPIO and bus routing, rail soft-start, provisioning |
| `core` | Byte codecs and checked ranges |
| `crc` | CRC-16 and CRC-32 |
| `fatfs` | FatFs configuration and SD block adapter; FatFs source is `third_party/libraries/fatfs` |
| `lora` | Addressed SX127x adapter over RadioLib |
| `storage` | Raw sectors and SD file access |
| `updi_uart` | C++ adapter for the pinned upditerm UART with C linkage |

Use a lowercase `snake_case` directory for a new library and keep real dependencies in its
manifest. Build with `mise run build`; run every check with `mise run check`.
