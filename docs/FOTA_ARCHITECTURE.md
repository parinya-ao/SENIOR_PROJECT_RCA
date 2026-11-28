# FOTA architecture and alignment status

Simulation is authoritative for configuration, behavior and storage. RCA consumes
its fingerprinted configuration export, Receiver EEPROM v3 and 416-sector raw
layout. The Bootloader authenticates active Flash before accessing optional SD.
Gateway firmware remains embedded by design. Hardware acceptance is pending;
see [the audit](audit/FOTA_DUPLICATION_AUDIT.md).

## Repository authority

```mermaid
flowchart LR
  P[Simulation Python and TLA+] -->|Behavior and storage contracts| C[RCA C++]
  C -->|Existing HMAC and SP800-108 contract| P
  C --> H[AVR adapters]
```

## Configuration generation

Simulation's `config/config.toml` is the editable source. RCA's copy is an export
whose exact source bytes are SHA256-checked before generation. A SHA256 fingerprint
detects edits and pins content; it is not an authenticity signature. The reference
export check detects a stale copy. Normal RCA builds need no sibling repository.

```mermaid
flowchart TD
  T[Simulation config/config.toml] --> P[Python constants and derived geometry]
  T --> X[tools/config/generate.py --export-rca]
  X --> E[RCA config/config.toml with fingerprint]
  E --> G[RCA tools/config/fota_config.py]
  G --> M[generated/fota_memory_layout.h]
  M --> B[App and boot board headers]
  M --> C[protocol_constants.h]
  G --> I[fota_platformio.ini]
```

From Simulation, run `mise run generate -- --export-rca ../SENIOR_PROJECT_RCA`,
then from RCA run `python3 tools/config/fota_config.py`.
Verify with the same export command plus `--check`, Simulation's
`mise run generate_check`, and RCA's `python3 tools/config/fota_config.py --check`.
Export twice to confirm identical bytes. The pytest export test does this.
Diagnostic radio board configuration remains in `config/lora_system.toml`;
Receiver FOTA geometry overrides only FOTA role outputs. FOTA radio values, retries, timing and control identity consume the canonical
export. Receiver operation tolerance remains distinct from radio launch tolerance.
Explicit demo timing and loss-campaign retry inputs are fixtures. Formal models
remain exclusively in Simulation.

## Receiver Flash

Both FOTA Receiver roles include the same generated geometry. Applications are
linked at their actual address, not relocated by shifting HEX records.

```mermaid
flowchart TB
  A[0x00000] --> B[BOOT: 24576 bytes / 48 pages]
  B --> C[0x06000]
  C --> D[APPCODE: 106496 bytes / 208 pages]
  D --> E[0x20000 exclusive]
```

Expected BOOTSIZE is `0x30`, CODESIZE `0x00`. Recorded hardware BOOTSIZE remains
`0x00`; no physical observation has been edited. Provisioning requires verified
MCU identity and explicit write authorization using the existing HIL procedure.

## Simulation SD layout

```mermaid
flowchart TB
  M[MBR] --> F[FAT32: LBA 2048, 126976 sectors]
  F --> H[GOLDEN.HDR]
  M --> R[RAW: LBA 129024, 416 sectors]
  R --> S[Staging: LBA 129024, 208 sectors]
  R --> G[Golden: LBA 129232, 208 sectors]
```

The 64 MiB media size is a Simulation fixture. It is distinct from physical SD
capacity. Receiver applications read FAT32 GOLDEN.HDR and compare it with the
persisted RawLayout. Boot uses the cached layout and raw reads without mounting
FAT. No extra metadata sector or marker format is accepted.

## Simulation Receiver EEPROM v3

All offsets below are relative to a 256-byte slot. Slot bases are 0 and 256.
Serialization is explicit little-endian; CRC16/CCITT-FALSE covers bytes 0–245.

```mermaid
flowchart TB
  A[Version: byte 0] --> B[Generation LE32: bytes 1–4]
  B --> C[Slot fields: bytes 5–25]
  C --> D[Candidate, active, outcome headers: bytes 26–181]
  D --> E[RawLayout: bytes 182–245]
  E --> F[CRC16: bytes 246–247]
  F --> G[Commit A5: byte 248, written last]
  G --> H[Unused erased FF: bytes 249–255]
```

RawLayout contains three LE32 LBAs and the 52-byte Golden header. The existing
valid slot survives until the alternate slot commits. Generation exhaustion and
inconsistent committed records fail closed. RCA serializes the same bytes;
legacy records are rejected without migration or erasure. Golden identity is
inferred from its persisted header, not an extra on-wire flag.

## Sender firmware loading

```mermaid
flowchart LR
  A[Simulation FIRMWARE.BIN and FIRMWARE.HDR] --> S[SenderCard validation and reads]
  S --> F[Python Sender FSM]
  B[RCA embedded .fota_image] --> H[GatewayHw ReadImage]
  H --> C[C++ Sender FSM]
```

The Gateway daughterboard SSOT does not establish an SD interface. No SD pins or
hardware support have been invented. The embedded source is EXPECTED_DIFFERENCE_BY_DESIGN. Bounds, exact linked
payload bytes, metadata and authentication remain checked. Its canonical
placement is 0xC800, below the old 0x10000 origin, so the current Receiver image
fits without changing the Gateway's protected tail. ELF checks reject overlapping
loads or out-of-range bytes.

## Simulation Sender FSM overview

These are successful-path summaries, not complete transition specifications.
Use the source and its tests for guards, tickets, retries and failure transitions.

```mermaid
stateDiagram-v2
  IDLE --> STARTING: session saved and START
  STARTING --> SENDING: valid START ACK
  SENDING --> WAIT_ACK: round sent
  WAIT_ACK --> SENDING: next fragment or page
  WAIT_ACK --> REQUEST_INSTALL: durable final page ACK
  REQUEST_INSTALL --> WAIT_RESULT: install intent saved
  WAIT_RESULT --> IDLE: authenticated result saved
  WAIT_RESULT --> ERROR: result unavailable or failure
```

## Simulation Receiver FSM overview

```mermaid
stateDiagram-v2
  IDLE --> PRECHECK: START
  PRECHECK --> RECEIVING: valid package and storage
  RECEIVING --> STAGING: complete page
  STAGING --> RECEIVING: write, sync, readback, checkpoint
  STAGING --> WAIT_INSTALL: final page committed
  WAIT_INSTALL --> VERIFYING: authenticated INSTALL
  VERIFYING --> COMMITTING: authenticated staged image
  COMMITTING --> REBOOTING: intent committed and read back
  REBOOTING --> STOPPED: reset
```

## Simulation Bootloader FSM overview

```mermaid
stateDiagram-v2
  CHECK --> RUN_APP: authenticate valid active Flash
  CHECK --> INSTALL: authenticated target or staged target
  CHECK --> RECOVERY: unsafe metadata or image
  INSTALL --> RUN_APP: claim, program, authenticate, finalize
  INSTALL --> RECOVERY: unsafe install
  RECOVERY --> RUN_APP: authenticate Golden, program, finalize
  RECOVERY --> WAIT_UPDI: unsafe recovery
  RUN_APP --> STOPPED: verified handoff
  RUN_APP --> WAIT_UPDI: unsafe finalization or handoff
```

Live differential tests replay the existing native event corpora against the
current Python reference, comparing contexts and ordered actions. A claimed target
that fails Flash authentication checks installed Golden before recovery; it does
not reinstall the claimed staged target.

## Authentication and key derivation

```mermaid
flowchart TD
  R[Root key and device identity] --> D[SP800-108 DEVICE-AUTH key]
  D --> P[Package HMAC-SHA256]
  D --> I[INSTALL-AUTH label and LE32 device plus uint8 key version]
  D --> S[STATUS-AUTH label and same identity context]
  D --> G[GOLDEN-IMAGE label and same identity context]
  I --> A[Authenticated INSTALL]
  S --> B[Authenticated STATUS]
  G --> C[Authenticated Golden image]
```

Purpose derivation uses counter `00000001`, label, NUL, context, and output-bit
length `00000100`, with four-byte big-endian counter and length. Python uses its
existing cryptography KBKDFHMAC; RCA retains its existing implementation. Demo
root/device credentials live in `simulation/fixtures.py` and are public test
material. Device operations derive keys from the supplied device key;
`Control.from_device_key` binds explicitly enrolled device/key-version values.
Golden verification uses the separate key even after installation into Flash.
The abstract TLA+ authenticated-image predicate is unchanged.

## Normal Simulation FOTA sequence

```mermaid
sequenceDiagram
  Sender->>Receiver: START and firmware fragments
  Receiver->>Receiver: Staging write, sync, readback, checkpoint
  Receiver-->>Sender: Final durable page ACK
  Sender->>Sender: Save pending install
  Sender->>Receiver: Authenticated INSTALL
  Receiver->>Receiver: Verify staged image and persist intent
  Receiver->>Bootloader: Reset
  Bootloader->>Bootloader: Claim, program, authenticate, commit outcome
  Bootloader->>Receiver: Verified handoff
  Receiver-->>Sender: Authenticated STATUS
  Sender->>Sender: Persist result
```

## Simulation Golden recovery

```mermaid
sequenceDiagram
  Bootloader->>EEPROM: Inspect intent and cached RawLayout
  Bootloader->>SD: Authenticate raw Golden with Golden key
  Bootloader->>Flash: Erase, write, read back each application page
  Bootloader->>Flash: Authenticate complete installed Golden
  Bootloader->>EEPROM: Commit active image and installation outcome
  Bootloader->>Application: Verified handoff
```

## Simulation boot without SD

```mermaid
flowchart TD
  R[Reset] --> E[Inspect persistent state]
  E --> A{Selected active Flash authentic?}
  A -->|Yes| H[Verify committed evidence and hand off]
  A -->|No| S[Authenticate required staging or Golden]
  S -->|Unavailable or invalid| U[Hold for UPDI]
  S -->|Valid| P[Install or recover and finalize]
  P --> H
```

Pending intent has additional claim and recovery rules in `fsm/bootloader.py`.
This diagram does not authorize booting an arbitrary old image over pending intent.
RCA initializes keys and metadata before optional SD access. Authenticated active
Flash can hand off with SD absent. Unprovisioned or incompatible journals fail
closed; provisioning requires an explicit, reviewed v3 EEPROM image.

## Differential verification at this checkpoint

```mermaid
flowchart LR
  V[Public test key and 12 identity contexts] --> P[Python KDF, firmware HMAC, control codec]
  V --> N[Native executable linked to actual RCA sources]
  P --> B[Compare complete bytes]
  N --> B
  B --> R[92 comparisons: keys, tags, packets, control and CRC]
```

Run Simulation `uv run pytest -q tests/test_rca_crypto.py`. The test finds RCA as a
sibling checkout or through `RCA_REPOSITORY`; unavailable source produces an
explicit skip. `tests/test_rca_storage.py` compares complete Sender and Receiver EEPROM images,
Receiver transactions reopened at each durable boundary, corruption rejection,
and POC-formatted SD media. `tests/test_rca_fsm.py` compares 2,769 Sender, 4,342
Receiver and 2,605 Bootloader events with the actual RCA implementations. Python
traces against TLC remain a separate check; this is bounded trace conformance,
not a claim of universal equivalence.

Firmware floor/high-water rejection has been removed. Older authenticated
firmware is permitted and can restore vulnerabilities fixed in newer versions.
Consumed-session replay protection and journal generation checks remain active.
