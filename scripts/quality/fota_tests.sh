#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "${BASH_SOURCE[0]}")/../.."
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
common="--driver-mode=g++ -std=c++17 -g -fsanitize=address,undefined -fno-omit-frame-pointer -DLORA_ROLE_RECEIVER=1 -Igenerated -Isrc -Istable_lib -Istable_lib/core -Istable_lib/crc -Istable_lib/avr128da28 -Istable_lib/sha256 -Istable_lib/updi_uart -Itests/fota"
strict="-Wall -Wextra -Wpedantic -Wconversion -Wsign-conversion -Wshadow -Wswitch-enum -Wformat=2 -Wundef -Werror"
shared="src/shared/fota/model.cpp src/shared/fota/packet.cpp src/shared/fota/authentication.cpp src/shared/fota/control.cpp"
libs="stable_lib/crc/crc16.cpp stable_lib/crc/crc32.cpp stable_lib/core/byte_codec.cpp stable_lib/sha256/SHA256.cpp stable_lib/sha256/Hash.cpp stable_lib/sha256/Crypto.cpp"
store="src/shared/fota/journal.cpp src/shared/fota/slot_record.cpp tests/fota/fake_eeprom.cpp"
declare -A sources=(
  [config]=""
  [partition]="stable_lib/core/byte_codec.cpp"
  [led]=""
  [model]="src/shared/fota/model.cpp"
  [policy]=""
  [debug]="src/shared/debug/debug.cpp"
  [packet]="$shared $libs"
  [authentication]="$shared $libs"
  [control]="$shared $libs"
  [journal]="src/shared/fota/journal.cpp tests/fota/fake_eeprom.cpp $shared $libs"
  [sender]="src/sender/fota_sender.cpp $shared $libs"
  [receiver]="src/receiver/app/fota_receiver.cpp $shared $libs"
  [boot]="src/receiver/bootloader/fota_boot.cpp $shared $libs"
  [sender_store]="src/sender/sender_store.cpp $store $shared $libs"
  [slot_record]="$store $shared $libs"
  [staging]="$shared $libs"
  [e2e]="tests/fota/e2e_eeprom.cpp src/shared/fota/journal.cpp src/shared/fota/slot_record.cpp src/sender/fota_sender.cpp src/sender/sender_store.cpp src/receiver/app/fota_receiver.cpp src/receiver/bootloader/fota_boot.cpp $shared $libs"
)
passed=0
names=(config partition model policy debug packet authentication control journal sender receiver boot sender_store slot_record staging led e2e)
if [[ ${1:-} == --negative ]]; then
  names=(partition model policy debug packet authentication control journal sender receiver boot sender_store slot_record staging e2e)
fi
for name in "${names[@]}"; do
  objects=()
  for source in "tests/fota/${name}_test.cpp" ${sources[$name]}; do
    object="$work/$(echo "$source" | tr '/' '_').o"
    if [[ $source == stable_lib/* || $source == tests/fota/fake_* || $source == tests/fota/e2e_eeprom.cpp ]]; then flags="-Wall -Wextra"; else flags="$strict"; fi
    if [[ ! -f $object ]]; then clang $common $flags -c "$source" -o "$object"; fi
    objects+=("$object")
  done
  clang --driver-mode=g++ -fsanitize=address,undefined "${objects[@]}" -o "$work/$name"
  if [[ $name == e2e && ${1:-} == --artifacts ]]; then
    python3 - "$work/header.bin" <<'PY'
import sys
from pathlib import Path
from tools.fota_media import image_header

key = bytes.fromhex("37a7a0fbf7f11bc1ef0362c9c7b0b7a06e87c2b9b664d3fdb6a3b3a1e72db64b")
image = Path("artifacts/fota/receiver-v2.bin").read_bytes()
Path(sys.argv[1]).write_bytes(image_header(image, key, 2))
PY
    "$work/$name" artifacts/fota/receiver-v1.bin artifacts/fota/receiver-v2.bin "$work/header.bin"
  else
    "$work/$name"
  fi
  echo "PASS $name"
  passed=$((passed + 1))
done
echo "FOTA host tests passed: $passed"
