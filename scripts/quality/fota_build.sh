#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.."
objcopy="${HOME}/.platformio/packages/toolchain-atmelavr/bin/avr-objcopy"
python3 tools/config/fota_config.py
pio run -e receiver_fota_v2
"$objcopy" -O binary -j .text -j .data .pio/build/receiver_fota_v2/firmware.elf generated/fota_receiver_v2.bin
python3 tools/config/fota_config.py --embed-image generated/fota_receiver_v2.bin --image-version 2
pio run -e sender_fota
pio run -e receiver_fota
pio run -e receiver_fota_boot
