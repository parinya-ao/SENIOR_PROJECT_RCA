# Receiver BOOT boundary

FOTA builds use the layout in [config/config.toml](../../../config/config.toml).
The linker gate checks every Flash load, including initialized data and
bootloader sections, and the BOOT-to-APPCODE interrupt handoff. Only the bounded
staging area is writable by firmware. BOOT verifies the pending image, retains
an authenticated active image on staging failure, and authenticates Golden
before recovery. The EEPROM journal retains the highest installed normal
version and the last consumed session.

Run `mise run test:fota:all` before preparing a physical campaign. The dry-run
plan is available through `mise run test:fota:hil`. Use
`python -m tools.fota_hil` for authorized live work.

- `prepare-provision --bench-ready --sd-device DEVICE --key-file FILE` backs up
  the enrolled Tracker and the authorized SD ranges, and outputs the exact
  provisioning plan and its approval digest.
- `provision` with the same bench and media arguments plus `--approval DIGEST`
  checks that plan again and records readback evidence. The SD card must
  already contain the required partitions. The boards must already share a
  provisioned device key, and V1 bootstrap requires an erased Tracker journal.
- `run --bench-ready --provision-receipt FILE --approval DIGEST` uses the
  campaign digest from dry-run and the verified provisioning receipt. It
  checks the installed Tracker and stops at the first failed campaign.
  Pass `--led-capture FILE` for timestamped independent sensor observations in
  CSV columns `version,phase,edge_ns`, with phase `idle` or `update`.

## Historical handoff fixture

The handoff directory also contains a standalone offline fixture. It verifies reset
vector validation, a jump to its fixture application address, and parking for
blank or altered vectors. PlatformIO APPCODE filters explicitly exclude this
directory.

The fixture records the legacy Receiver layout and a separate test application
address. Use the generated FOTA layout for installer work.

Microchip AN3341 describes the AVR DA BOOT, APPCODE, and APPDATA sections and
self-programming constraints. The AVR128DA silicon errata documents that
multi-page erase can cross a protected-section boundary. Installer work needs
its own approved memory map and silicon review.

The offline fixture is run by python tools/receiver_boot.py OUTPUT_DIR. It does
not program hardware. BOOT fuses, Flash, physical handoff, FOTA transfer, and
power-failure recovery were not tested in this session.

References: [Microchip AN3341](https://onlinedocs.microchip.com/oxy/GUID-CBA6F7C8-69DB-44BF-ACE3-6949CC30E98A-en-US-5/GUID-1FBA83BB-35A7-4B9D-A92E-8A9C7CB8DED6.html),
[AVR128DA silicon errata DS80000882F](https://ww1.microchip.com/downloads/aemDocuments/documents/MCU08/ProductDocuments/Errata/AVR128DA-28-32-48-64-SilConErrataClarif-DS80000882.pdf).
