# `stable_lib`

`platformio.ini` sets `lib_dir = stable_lib`. Libraries keep their public headers, implementation files, and any manifest
directly in their own directory. The
`library.json` manifests use `srcDir = "."` and `includeDir = "."`; keep C++
namespaces in code, not in additional filesystem levels. The only nested files
are the vendored protothread headers under `task/pt/`.

| Library | Responsibility |
|---|---|
| `avr128da28` | AVR ADC, GPIO and bus routing, provisioning, RTC, and device primitives |
| `core` | Byte codecs, checked ranges, and fixed-capacity ring buffer |
| `debug` | Firmware debug logging and assertions via `debug.h` |
| `gnss` | GNSS receiver integration |
| `logger` | Compact firmware logging helpers |
| `lora` | Addressed SX127x adapter and four-byte RadioHead header codec |
| `printf` | Reduced-footprint formatted output |
| `storage` | Raw sectors, templated SD storage, and SD file utilities |
| `task` | Cooperative scheduler and its vendored protothread headers |
| `time` | RTC-backed sleep, wall-clock conversions, and Time 1.6.1 integration |
| `updi_uart` | C++ adapter compiling the pinned upditerm UART with C linkage |

## Adding and checking libraries

Use a lowercase `snake_case` directory for a new library. Put its `.h`, `.c`,
and `.cpp` files beside `library.json`; give public headers distinct,
responsibility-based names when libraries would otherwise export the same
include name. Keep real dependencies in the manifest and avoid compatibility
wrappers for paths used only inside this repository.

Build the exercised firmware profiles with `pio run -e sender_hello`,
`pio run -e receiver`, `pio run -e sender`, `pio run -e sender_arq_test`, or
`pio run -e receiver_arq_test`. Run the local tests with
`rtk python3 -m unittest discover -s tests`. The combined formatter, static
analysis, documentation, host-test, and firmware-build gate is
`rtk bash scripts/quality/check_cpp.sh`.

The role entry points, Gateway scheduler and I2C tasks, and reliable and ARQ application orchestration live under [src](../src).
