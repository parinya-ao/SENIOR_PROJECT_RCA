# Receiver BOOT

BOOT owns the first 24 KiB (48 pages) of Flash; the application starts at `0x6000`. It
verifies the pending staged image, retains the authenticated active image if staging fails,
authenticates Golden before recovery, and is the only code that writes the application range.
The linker audit checks every Flash load, including initialized data, and the BOOT-to-APPCODE
interrupt handoff.

Layout values come from `generated/fota_memory_layout.h`. Run `mise run check` before a
physical campaign; `python -m tools fota hil` is the approval-gated live path and never runs
from the gate.

AN3341 describes the AVR DA BOOT, APPCODE and APPDATA sections. The AVR128DA silicon errata
notes that multi-page erase can cross a protected-section boundary; keep that workaround.
