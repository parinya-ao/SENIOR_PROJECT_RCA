# RCA Python Tools: SSOT-First Hexagonal Refactor Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Turn `SENIOR_PROJECT_RCA/tools/` (22.7k LOC, 117 files) into a strictly typed hexagonal toolchain where every FOTA value comes from the exported canonical contract and Intel HEX firmware can be prepared, authenticated and orchestrated for an A→B→A HIL campaign.

**Architecture:** Capability packages (`core`, `contract`, `firmware`, `security`, `hardware`, `storage`, `fota`, `telemetry`, `diagnostics`, `quality`, `integrations/platformio`) behind one Typer CLI (`python -m tools`). Domain code is pure; adapters (avrdude, serial, block device, objdump, PlatformIO) implement `typing.Protocol` ports; `tools/bootstrap.py` is the only composition root. Tach enforces direction.

**Tech Stack:** Python 3.14, uv, mise, Typer (already a dependency), stdlib `tomllib`/`hashlib`/`hmac`/`binascii`/`secrets`, `cryptography`, pytest + pytest-cov, `hypothesis` (new dev dependency), ruff, mypy strict, tach 0.35.3.

**Spec:** the user's "MASTER TASK — Refactor Python Tools into a Strictly Typed Modular Hexagonal Architecture" message (30 phases). Step 0 copies this plan to `SENIOR_PROJECT_RCA/docs/superpowers/plans/2026-11-28-tools-hexagonal.md`.

## Context

The user flagged `SENIOR_PROJECT_RCA/tools` as "not using SSOT config, this is risk". The measured evidence:

- Seven non-canonical config sources still live in `config/`: `application.toml`, `arq_test.toml`, `lora_system.toml`, `radio_915.toml`, `rf_stress.toml`, `current_hardware.toml` and `lora_chat.json`. 23 tools and 13 tests read them by path.
- Legacy geometry is hardcoded in tools: `receiver_boot.py:22-40` (`PAGE_SIZE=512`, `FLASH_SIZE=131072`, `APP_START=0x5800`, `_REVIEWED_BOOTSIZE=44`), `boot_analysis.py:71` (default `0x5800`), `rf_proof.py:1472` (`0x5800`), `rca/analyze.py:326` (`131072`), `fota_media.py:8` and `fota_config.py:16` (`512`), and `fota_hil.py:38-39` (fuse offsets 7/8).
- There are two HEX paths. The strict stdlib parser is `device_detection/firmware_identity.py:_parse_ihex`, used by `rf_proof`, `fota_hil` and `rca/analyze`. `sender/main.py` uses `intelhex`, which is the only mypy error. `config/fota_artifacts.py:image_bytes` expands `range(start, max(memory)+1)`, so a stray high address allocates without bound.
- Baseline: ruff reports 851 errors; `ruff format --check` passes on 71 files; mypy reports 1 error (intelhex untyped); `tach.toml` is missing; `tests/` holds 88 flat files. RCA pytest last passed with 512 passed and 6 skipped, before the last commit; Task 0 re-measures it.

### Decisions (user-confirmed)

- **Plan shape:** one master plan covering A–K, staged by risk, with A–F delivered first to reach HIL early. Every migration ends green.
- **Lint and type debt:** the 851 ruff errors are baseline debt. New and migrated modules must pass ruff, mypy `--strict`, tach and pytest, with no new violations. The final target is zero of each.
- **Anti-rollback:** AGENTS.md wins. No anti-rollback or high-water anywhere, and rollback is allowed in the test campaign (A→B→A). Version numbers are build identity, traceability and HIL evidence only. Keep HMAC, session replay protection, journal generation counters, Golden recovery, the protocol, the storage format and the FSM unchanged.
- **Tests:** a test file moves into `tests/{unit,integration,conformance,architecture,hil}` only when the module it covers moves. New tests start in the new folders.

### Decisions (mine, from evidence)

- **No pydantic in `tools/contract`.** `tools/config/platformio_generate.py` runs inside PlatformIO's SCons Python, and `check:ssot` runs `python3 tools/config/fota_config.py` with the system Python, so the contract must import only the stdlib. Strictness comes from `contract/schema.py`, which uses frozen dataclasses plus an explicit `require_keys(table, required, optional=())` that rejects missing keys, unknown keys and wrong types. This is a Chesterton's fence finding, recorded in the audit.
- **One HEX parser: the existing strict stdlib `_parse_ihex`, moved.** It already rejects bad checksum, length, data after EOF, missing EOF, conflicts and unsupported types. Drop `intelhex` from `sender/main.py` and then from `pyproject.toml`, because it is untyped and redundant.
- **`current_hardware.toml` is hardware enrollment, not config.** It moves to `hardware/enrollment.toml` (tracked) with values unchanged. `config/` ends with exactly `config.toml` and `constraint.toml`.
- **RCA-only values go into the POC canonical files.** Bench and diagnostic values from the other six files move into POC `config/config.toml` sections `[diagnostics.arq]`, `[diagnostics.rf_stress]`, `[diagnostics.chat]`, `[diagnostics.legacy_boot]` and `[diagnostics.legacy_radio]`. Pins go into `constraint.toml` under `[boards.<role>.pins]`. Duplicated PHY values are deleted, not copied. `--export-rca` carries all of it. This is the decision made earlier in this session.
- **Historical geometry stays labelled, never silently remapped.** The 0x5800 / BOOTSIZE 44 layout becomes `[diagnostics.legacy_boot]` (`boot_pages = 44`), read only by `diagnostics/boot` and `diagnostics/rca`. Active FOTA paths use `contract.receiver`.

## Global Constraints

- Receiver, derived and never typed into code: Flash 131072, page 512, BOOT 24576 (48 pages), APP 106496 (208 pages), APP_START 0x6000, APP_END 0x20000, BOOTSIZE 0x30, CODESIZE 0x00.
- Gateway, derived: image region 0xC800..0x1FC00 (78848 bytes), with no bootloader and no SD.
- LED intervals come from the canonical `slow_interval_ms = 2000` and `fast_interval_ms = 200`.
- No absolute sibling-repo path at runtime. POC paths are allowed only in conformance tests, which skip when `POC_ROOT` is unset.
- Key storage is USERROW (`usersig`), as read by `stable_lib/avr128da28/provisioning.cpp:ReadHmacKey`. The key is 32 bytes and never appears in TOML, headers, build flags, argv, logs, manifests or `repr`.
- Hardware writes, RF transmission, SD writes and fuse writes are never run by this plan. Dry-run is the default. `run` requires the existing `--approval` flow.
- Commits stay on branch `refactor/canonical-contract` in RCA, one commit per green task, with no push. Each message ends with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- Each task gate is: `uv run --locked --no-sync ruff check <touched>`, `ruff format --check <touched>`, `mypy --strict <touched>`, `tach check`, `pytest -q`, plus `mise run check:ssot` when config is touched.

## Review Focus

1. **HEX with an address far outside Flash** (for example ELA `0xFFFF`). Expected: rejected before any buffer is built. Test `test_far_address_rejected_without_allocation` in Task 3.
2. **HEX that is valid but linked at the old 0x5800 origin.** Expected: rejected for receiver app with "origin", not relocated. Test `test_legacy_origin_rejected` in Task 3.
3. **An image that fits the Receiver (≤106496) but exceeds the Gateway (>78848).** Expected: rejected by `prepare` for role gateway before any programming plan. Test `test_gateway_capacity_exceeded` in Task 3.
4. **A key file that is group-readable, all-0x00, all-0xFF or 31 bytes.** Expected: refused, with the error text never containing key bytes. Test `test_key_errors_never_echo_bytes` in Task 5.
5. **A stale `FOTA_SUCCESS <session>` line from an earlier session in the capture.** Expected: `OUTCOME_UNKNOWN`, never PASS. Test `test_replayed_success_line_is_not_pass` in Task 8.

---

### Task 0: Baseline and inventory (Migration A)

**Files:**
- Create: `docs/verification/tools-baseline-2026-11-28.md`
- Create: `docs/verification/tools-inventory.md`

- [ ] Copy this plan to `docs/superpowers/plans/2026-11-28-tools-hexagonal.md`.
- [ ] Run and record exact numbers:
  - `ruff check tools tests --statistics`
  - `ruff format --check`
  - `mypy`
  - `pytest -q`
  - `mise run check:ssot`
  - `mise run test:fota`
  - `mise run build:fota` (flash and RAM per environment)
  - Python file count, SLOC and largest module
  - `grep -c '\bAny\b'`, `type: ignore` and `noqa` counts
  - Typer/argparse command count
  - Import cycles, via a one-off `python -c` graph over `ast` imports kept in scratchpad, not committed
- [ ] Write one row per module in `tools-inventory.md`: path, responsibility, config inputs, side effects (HW / FS / subprocess / serial), consumers (mise, scripts, PIO, tests, docs) and one of KEEP / MOVE / EXTRACT / MERGE / REPLACE / DEPRECATE / DELETE with evidence.
- [ ] Commit: `docs: record tools baseline and module inventory`.

### Task 1: Core value objects (Migration B)

**Files:**
- Create: `tools/core/{__init__,errors,geometry,identity}.py`
- Test: `tests/unit/test_core_geometry.py`

**Interfaces (produced):**
- `class ContractError(ValueError)`, `class FirmwareError(ValueError)`, `class SafetyError(RuntimeError)`
- `@dataclass(frozen=True) FlashRegion(start: int, end: int)`, with `.size` and `.contains(other: FlashRegion) -> bool`. Construction rejects `start < 0` and `end <= start`.
- `@dataclass(frozen=True) FlashGeometry(flash_bytes: int, page_bytes: int, erased_byte: int)`, with `.pages(size: int) -> int` (ceil) and `.padded(size: int) -> int`.
- `class DeviceRole(StrEnum)`: `RECEIVER = "receiver"`, `GATEWAY = "gateway"`
- `@dataclass(frozen=True) DeviceIdentity(role: DeviceRole, usb_path: str, signature: str, serial: str)`

- [ ] Write the failing test. Use Hypothesis `@given(st.integers(1, 2**17))` to assert `padded(n) % 512 == 0` and `padded(n) - n < 512`. Assert `FlashRegion(0x6000, 0x20000).size == 106496` and that `FlashRegion(5, 5)` raises `ContractError`.
- [ ] Run `uv run --locked pytest tests/unit/test_core_geometry.py -q` and confirm it fails with `ModuleNotFoundError: tools.core`.
- [ ] Implement it. Add `hypothesis` to dev dependencies with `uv add --dev hypothesis` and commit `uv.lock`.
- [ ] Run the test and confirm it passes. Run the gate.
- [ ] Commit: `feat(core): add flash geometry, region and device identity values`.

### Task 2: Contract package plus legacy config consolidation (Migration B, the SSOT fix)

**Files:**
- Create: `tools/contract/{__init__,schema,loader,derivation,generation}.py`
- Modify (POC repo): `config/config.toml` and `config/constraint.toml`, adding the namespaced sections from Decisions; `src/payload/constants.py` `_Config`/`_Constraint`, adding the matching fields (diagnostics are opaque to POC: `dict[str, dict[str, int | str | bool | list[int]]]` under `extra="forbid"` at top level only).
- Modify (RCA): `tools/config/fota_config.py`, which becomes a thin wrapper calling `tools.contract`; `generate_lora_config.py`, `validate_lora_ssot.py`, `application_config.py`, `arq_config.py` and `platformio_generate.py`, which all read `tools.contract.load_contract`; `hardware_registry.py`, which reads `hardware/enrollment.toml`; plus the 23 tool consumers and 13 tests listed by `grep -rlE "application\.toml|arq_test\.toml|lora_system\.toml|radio_915\.toml|rf_stress\.toml|current_hardware\.toml|lora_chat\.json"`.
- Delete: the six legacy files from `config/`, only after the grep returns zero. `git mv` moves `current_hardware.toml` to `hardware/enrollment.toml`.
- Test: `tests/unit/test_contract_loader.py` and `tests/architecture/test_single_config_authority.py`

**Interfaces (produced):**
- `load_contract(root: Path) -> Contract` reads `root/config/config.toml` and `constraint.toml` with `tomllib` and verifies the combined fingerprint. It reuses the fingerprint logic in `fota_config._export_body` and the three-line header, moved here.
- `@dataclass(frozen=True) Contract` has these fields:
  - `fingerprint: str`, `geometry: FlashGeometry`
  - `receiver: RoleMemory`, `gateway: RoleMemory`
  - `led_slow_ms: int`, `led_fast_ms: int`
  - `sd: SdLayout`, `eeprom: EepromLayout`
  - `radio: RadioPhy`
  - `diagnostics: Mapping[str, Mapping[str, object]]`
  - `raw: Mapping[str, object]`, a read-only view for generators only
- `RoleMemory` has `boot_region: FlashRegion | None`, `app_region: FlashRegion`, `image_source: FlashRegion | None`, `bootsize_fuse: int`, `codesize_fuse: int`, `fuse_offsets: FuseOffsets`, `has_sd: bool` and `has_bootloader: bool`.
- `require_keys(table: Mapping[str, object], name: str, required: frozenset[str], optional: frozenset[str] = frozenset()) -> None` raises `ContractError` naming the table and key.
- `generation.render(contract: Contract) -> dict[Path, str]` contains the existing `fota_config.render` output, unchanged.

- [ ] Write the failing tests:
  - `test_receiver_derived_geometry` asserts every Global Constraints value.
  - `test_gateway_image_capacity_78848`.
  - `test_unknown_key_rejected`, `test_missing_key_rejected` and `test_edited_export_rejected` work on tmp copies.
  - `test_config_dir_has_only_canonical_files` asserts `{p.name for p in Path("config").iterdir()} == {"config.toml", "constraint.toml"}`.
  - `test_no_tool_reads_legacy_config` uses `ast` to scan `tools/**/*.py` for the seven legacy filenames and expects zero hits.
  - `test_contract_is_stdlib_only` runs `python3 -I -c "import tools.contract"` with the system interpreter (PlatformIO constraint).
- [ ] Run them and confirm they fail with ModuleNotFound, then the legacy-file asserts fail.
- [ ] Do the POC side first:
  - Add the sections and loader fields.
  - Add a POC test asserting the new sections round-trip.
  - Run `uv run python tools/config/generate.py --export-rca ../SENIOR_PROJECT_RCA` and then `--check`.
  - Run the POC `uv run pytest -q`.
  - Commit in POC: `feat: carry RCA diagnostic and board sections in canonical config`.
- [ ] Implement `tools/contract`. Repoint consumers one legacy file at a time, running `mise run check:ssot`, `mise run test:fota` and pytest after each. Delete each legacy file when its grep is empty.
- [ ] Replace the active-path literals:
  - `fota_media.SECTOR_BYTES` becomes `contract.sd.sector_bytes`.
  - `fota_config.SD_SECTOR_BYTES` becomes the contract value.
  - `fota_hil.FUSE_CODESIZE/FUSE_BOOTSIZE` become `contract.receiver.fuse_offsets`.
  - The `receiver_boot` FOTA-path helpers take `RoleMemory`.
  - The `0x5800` and `44` literals in `receiver_boot.py`, `boot_analysis.py`, `rf_proof.py` and `rca/analyze.py` become `contract.diagnostics["legacy_boot"]`.
- [ ] Confirm the tests pass. Run `mise run build:fota` and confirm the flash bytes are identical to Task 0.
- [ ] Run the gate. Commit: `refactor(contract): single canonical contract; retire legacy config files`.

### Task 3: Firmware preparation (Migration C, the highest-value task)

**Files:**
- Create: `tools/firmware/{__init__,domain,ports,validation,service,manifest}.py` and `tools/firmware/adapters/{intel_hex,avr_elf}.py`
- Modify:
  - `device_detection/firmware_identity.py` re-exports `parse_ihex_image` and `normalize_ihex_region` from `firmware.adapters.intel_hex` as a temporary shim.
  - `config/fota_artifacts.py` calls `prepare_firmware` and `avr_elf.inspect_elf`.
  - `sender/main.py` uses the service.
  - `pyproject.toml` drops `intelhex`.
- Test: `tests/unit/test_firmware_prepare.py` and `tests/integration/test_firmware_elf.py` (the second skips when `avr-objdump` is absent)

**Interfaces (produced):**
- `parse_intel_hex(text: str, *, limit: FlashRegion) -> Mapping[int, int]` is the moved `_parse_ihex` with semantics unchanged. It adds a check on each data record that `limit.start <= address < limit.end`, which bounds memory to the input size.
- `@dataclass(frozen=True) FirmwareTarget(role: DeviceRole, region: FlashRegion, geometry: FlashGeometry, capacity: int)` comes from `FirmwareTarget.for_role(contract, role)`. For the receiver it uses `app_region` with capacity 106496. For the gateway source it uses `gateway.image_source` with capacity 78848.
- `@dataclass(frozen=True) FirmwareImage(start: int, payload: bytes, geometry: FlashGeometry)` exposes:
  - `.end`, `.size`
  - `.sha256: str`, `.crc32: int` (via `binascii.crc32`)
  - `.page_count`
  - `.programming_bytes`, which is the payload padded with `erased_byte` to a page
  - `.readback_region(region) -> bytes`
- `prepare_firmware(source: Path, target: FirmwareTarget) -> FirmwareImage` validates:
  - The image is non-empty.
  - `min(address) == target.region.start`; otherwise "origin" (no relocation).
  - `max(address) < target.region.end`.
  - `size <= target.capacity`.
  - The image does not overlap the boot region.
  - Gaps are filled with `erased_byte`.
- `inspect_elf(elf: Path, target: FirmwareTarget, *, boot: bool) -> None` wraps the existing `fota_artifacts.inspect_elf`, `_vectors` and `_interrupt_contract` logic, moved without change.
- `ArtifactManifest` is a TypedDict with these keys: `schema_version`, `environment`, `role`, `firmware_version`, `build_id`, `contract_fingerprint`, `source_sha256`, `start`, `end`, `size`, `sha256`, `crc32`, `page_count` and `files`. Keys that `fota_hil._verified_artifacts` already reads stay byte-compatible.
- `write_manifest(path: Path, manifest: ArtifactManifest) -> None` serialises with `json.dumps(sort_keys=True)`, writes a temp file plus `os.replace`, and raises `FirmwareError` if the target exists with different content.

- [ ] Write the failing tests for the 20 cases in spec §23.1 by these names:
  - `test_valid_hex`
  - `test_bad_checksum`
  - `test_bad_length`
  - `test_missing_eof`
  - `test_data_after_eof`
  - `test_empty_image`
  - `test_extended_linear`
  - `test_extended_segment`
  - `test_conflicting_overlap`
  - `test_boot_overlap`
  - `test_legacy_origin_rejected`
  - `test_max_app_boundary_accepted` (size 106496)
  - `test_far_address_rejected_without_allocation`
  - `test_sparse_gap_filled_ff`
  - `test_exact_page_aligned`
  - `test_partial_final_page` (`programming_bytes` length 512·k, payload unchanged)
  - `test_gateway_capacity_exceeded` (78849 bytes)
  - `test_elf_hex_mismatch`
  - `test_bad_vector`
  - `test_bad_reset`

  Build fixture HEX from `tests/fixtures/hex.py:records(...)`, a tiny encoder that reuses `receiver_boot.ihex`.
- [ ] Add a Hypothesis property: for random sparse byte maps inside the region, `prepare(...).payload` equals the independent reference `bytes(m.get(a, 0xFF) for a in range(start, max+1))`, and `len(programming_bytes) % 512 == 0`.
- [ ] Run the tests and confirm they fail. Implement. Confirm they pass.
- [ ] Add a regression check: `mise run build:fota` must produce manifests whose `sha256` values equal Task 0's.
- [ ] Add a CLI entry with Typer, in `tools/cli.py`, `tools/__main__.py` and `tools/bootstrap.py`:
  - `firmware inspect <hex> --role receiver|gateway` prints JSON.
  - `firmware prepare <hex> --role ... [--out DIR]` writes `.bin` and the manifest only when `--out` is given.
- [ ] Write `tests/integration/test_cli_firmware.py` using `typer.testing.CliRunner`.
- [ ] Run the gate. Commit: `feat(firmware): one strict HEX pipeline with typed image and manifest`.

### Task 4: Tach boundaries and quality tasks (Migration B/C enforcement)

**Files:**
- Create: `tach.toml` and `tests/architecture/test_layers.py`
- Modify: `mise.toml`, adding `quality:check` as ruff check + format check + `mypy --strict tools/core tools/contract tools/firmware tools/security tools/fota tools/telemetry` + `tach check` + pytest with `--cov=tools/core --cov=tools/contract --cov=tools/firmware --cov=tools/security --cov-branch --cov-fail-under=90`; and changing `check:ssot` to run `uv run --locked --no-sync python -m tools contract check` (the old commands stay inside it).

These rules go in `tach.toml`:
- `core` depends on nothing.
- `contract` depends on `core`.
- `firmware` and `security` depend on `core` and `contract`.
- `storage` depends on `core`, `contract` and `security`.
- `hardware` depends on `core` and `contract`.
- `fota` depends on `core`, `contract`, `firmware`, `security` and `storage` ports, and never on `hardware.adapters` or `diagnostics`.
- `telemetry` depends on `core`.
- `diagnostics` may depend on any public capability.
- `cli` and `bootstrap` may depend on everything.
- Legacy top-level modules sit in a temporary `legacy` group that may depend on anything but nothing new may depend on. This is not `tach sync`.

- [ ] Write `test_layers.py`. It runs `tach check` and asserts exit 0. A second test writes a temp module `tools/firmware/_bad.py` that imports `tools.hardware` and expects failure, then removes it.
- [ ] Run it red, then add `tach.toml`, then run it green.
- [ ] Run the gate. Commit: `build: enforce module boundaries with tach and add quality:check`.

### Task 5: Security, meaning KDF, HMAC and the key store (Migration D)

**Files:**
- Create: `tools/security/{__init__,kdf,authentication,ports}.py` and `tools/security/adapters/file_keystore.py`
- Modify: `fota_media.py`, which moves `golden_key`, `image_header` and the HMAC/CRC helpers here and keeps re-export shims; and `fota_hil._key_file`, which uses the keystore.
- Test: `tests/unit/test_keystore.py` and `tests/conformance/test_crypto_vectors.py`

**Interfaces (produced):**
- `derive_purpose_key(device_key: bytes, label: bytes, context: bytes) -> bytes` is the existing SP800-108 logic with its labels from the contract.
- `golden_key(...)` and `image_header(...)` keep their current signatures, moved.
- `class KeyStore(Protocol)` has `def load(self) -> DeviceKey` and `def create(self) -> DeviceKey`.
- `DeviceKey` is a frozen object whose `__repr__`/`__str__` return `"DeviceKey(<redacted>)"` and whose `.material: bytes` holds the key.
- `FileKeyStore(path: Path)` behaves like this:
  - `create` uses `secrets.token_bytes(32)` and `os.open(O_CREAT|O_EXCL|O_WRONLY, 0o600)`, and refuses to overwrite.
  - `load` rejects mode & 0o077, length ≠ 32, all-0x00 and all-0xFF.
  - Errors never include key bytes.

- [ ] Write the failing tests:
  - `test_create_is_600_and_32_bytes`
  - `test_create_refuses_overwrite`
  - `test_load_rejects_group_readable`
  - `test_key_errors_never_echo_bytes`, which uses a key file filled with `b"\xAB"*31` and asserts `"ab" not in str(err).lower()`
  - `test_repr_redacted`
  - Conformance tests that compare KDF, HMAC, CRC32 and the INSTALL/STATUS/Golden tags against the POC golden vectors already used by POC `tests/test_rca_crypto.py`. These are copied as JSON into `tests/fixtures/crypto_vectors.json` with a provenance comment, and an extra test runs live against POC only when `POC_ROOT` is set.
- [ ] Run them red, implement, run them green.
- [ ] Add CLI `security keygen --output secrets/hil_device.key`. It prints only the path and the SHA-256 of the path name, never key bytes.
- [ ] Confirm `secrets/` is in `.gitignore`, and add it if missing.
- [ ] Run the gate. Commit: `feat(security): typed KDF/HMAC and exclusive file keystore`.

### Task 6: Hardware ports and adapters (Migration E)

**Files:**
- Create: `tools/hardware/{__init__,domain,ports,discovery,preflight,programming}.py` and `tools/hardware/adapters/{usb,serial,avrdude}.py`
- Modify: `device_detection/*`, which gets moves plus shims; and `receiver_boot.py` (`read_snapshot`, `require_preserved`, `AVRDUDE`) and the `fota_hil._base_programmer`/`_page_args`/`_same_target_args`, which move into `hardware/adapters/avrdude.py` with the command lines unchanged.
- Test: `tests/unit/test_hardware_preflight.py`

**Interfaces (produced):**
- Ports:
  - `DeviceDiscovery.discover() -> tuple[DeviceIdentity, ...]`
  - `FuseReader.read(identity) -> bytes`
  - `FlashReader.read(identity, region) -> bytes`
  - `DeviceProgrammer.program_pages(identity, image: FirmwareImage, region: FlashRegion, approval: WriteApproval) -> None`
- `WriteApproval` is a frozen object holding `(identity, region, token)`. It is built only by `preflight.approve(plan, token)`, where the token comes from the existing `--approval` flow.
- `preflight.check(expected: Enrollment, found: tuple[DeviceIdentity, ...], fuses: Mapping[DeviceRole, bytes], contract) -> PreflightReport` covers missing, duplicate role, wrong signature or serial, and fuses ≠ `contract.<role>.bootsize_fuse/codesize_fuse`.
- `programming.plan(...)` is pure and rejects ranges outside `region`.

- [ ] Write the failing tests with fakes:
  - `test_missing_device`
  - `test_duplicate_role`
  - `test_wrong_signature`
  - `test_wrong_fuse_geometry`
  - `test_unapproved_write_refused`
  - `test_out_of_range_refused`
  - `test_programmer_timeout_is_safety_error`
  - `test_readback_mismatch`
  - `test_cleanup_runs_on_failure`
- [ ] Add a golden-argv test asserting that `avrdude` argv for a page write equals the argv built by today's code from `fota_hil._page_args`, with the snapshot taken before the move.
- [ ] Run the tests red, implement, run them green.
- [ ] Add CLI `hardware discover` (read-only) and `hardware preflight` (read-only).
- [ ] Run the gate. Commit: `refactor(hardware): ports, fail-closed preflight, unchanged avrdude argv`.

### Task 7: Storage (Migration E)

**Files:**
- Create: `tools/storage/{__init__,layout,journal,provisioning}.py` and `tools/storage/adapters/{file_device,block_device}.py`
- Modify: `fota_media.py`, which is split into these modules and then deleted once its consumers move; and `fota_hil._sd_open`/`_read_at`/`_write_sd`, which move into `block_device.py`.
- Test: `tests/unit/test_storage_layout.py` and `tests/conformance/test_storage_poc.py`

**Interfaces (produced):**
- `SdLayout` is derived from the contract: raw type 0xDA, 2×208 slot sectors, and Golden at the POC RawLayout.
- `journal.encode_record(...) -> bytes` and `decode_record(bytes) -> JournalRecord` follow EEPROM v3: CRC at 246–247, marker at 248, used at 249, slot size 256, and the generation counter preserved.
- `BlockDevice(Protocol)` has `read(offset, size)` and `write(offset, data, approval: SdWriteApproval)`.
- `FileDevice(path)` is for tests. `LinuxBlockDevice(path)` checks `BLKSSZGET`, capacity and mount state, and rejects any write outside the approved partition range or into the Golden slot unless `approval.scope == "provision"`.

- [ ] Write the failing tests: offsets equal 246/248/249/256; a round-trip of a record; a byte-identical match with the POC `simulation/eeprom.py` vectors (copied fixture); `test_golden_write_refused_in_campaign_scope`; and `test_write_outside_partition_refused`.
- [ ] Run them red, implement, run them green.
- [ ] Move `tests/test_fota_media*.py` into `tests/unit/` with the module.
- [ ] Run the gate. Commit: `refactor(storage): typed SD layout and journal with file and block adapters`.

### Task 8: FOTA application and the A/B HIL campaign (Migration F, which reaches HIL)

**Files:**
- Create: `tools/fota/{__init__,domain,ports,package,campaign,verification}.py` and `tools/fota/adapters/gateway.py`
- Modify: `fota_hil.py`, which becomes a thin wrapper over `fota.campaign` with the `dry-run`, `prepare-provision` and `run` subcommands preserved; and `fota_validation.py`, `fota_metrics.py` and `installed_rf.py`, which consume the new services.
- Test: `tests/unit/test_fota_campaign.py` and `tests/hil/test_fota_happy_path.py` (marker `hil`, deselected by default with `-m "not hil"` in `pyproject` `addopts`)

**Interfaces (produced):**
- `class Outcome(StrEnum)`: `PASS`, `FAIL`, `BLOCKED`, `UNVERIFIED`, `OUTCOME_UNKNOWN`
- `@dataclass(frozen=True) Step(slot: Literal["A","B"], version: int, led_ms: int, image: FirmwareImage)`
- `plan_campaign(contract, start_version: int, updates: int) -> tuple[Step, ...]` alternates A (`led_slow_ms`) and B (`led_fast_ms`). Versions are plain increasing integers used as build identity only, and nothing rejects a lower version.
- Ports:
  - `GatewayImageLoader.load(image, approval)`
  - `UpdateController.start() -> None`, which sends the existing `CMD_START = "F"`
  - `UpdateObserver.wait(session_after: int, deadline_s: float) -> SessionResult`
  - `InstalledImageVerifier.verify(step) -> Outcome`
  - `EvidenceSink.write(record)`
- `run_campaign(plan, ports, clock: Callable[[], float]) -> CampaignReport`:
  - It uses `time.monotonic` deadlines.
  - It is PASS only when the session is greater than the prior session, the `FOTA_SUCCESS` matches that session, the build_id matches the step, and the readback SHA equals `image.sha256`.
  - The LED is `UNVERIFIED` unless an `LedSensor` port is wired.
  - It reconciles a pending transaction before allocating the next one, using the existing `terminal_session`/`tracker_ready` logic, moved.

- [ ] Write the failing tests with fake ports:
  - `test_dry_run_has_no_side_effects`, where the fakes record calls and expect zero writes
  - `test_happy_path_A_B_A`
  - `test_rollback_version_allowed`, where B v4 is followed by A v3 and the plan is accepted
  - `test_artifact_verification_failure_blocked`
  - `test_auth_failure_is_fail`
  - `test_replayed_success_line_is_not_pass`
  - `test_build_id_mismatch_fail`
  - `test_gateway_program_failure_blocked`
  - `test_pending_reconciled_first`
  - `test_timeout_is_outcome_unknown`
  - `test_interrupted_campaign_keeps_evidence`
  - `test_led_unverified_without_sensor`
  - `test_ten_cycle_plan_alternates`
- [ ] Run them red, implement, run them green.
- [ ] Add CLI `fota plan --updates 2|10` (JSON) and `fota run --approval ...`, which delegates to the existing approval gate.
- [ ] Run `mise run test:fota:hil -- dry-run` offline and record the output.
- [ ] Run the gate. Commit: `feat(fota): typed A/B campaign with correlated outcomes`.
- [ ] Write `docs/verification/hil-happy-path.md`. It covers operator steps, the required approvals, the evidence layout and the acceptance rule (A→B→A, then 10 cycles). Mark real-hardware execution as BLOCKED_HARDWARE until the operator authorises it.

### Task 9: Telemetry (Migration G)

**Files:**
- Create: `tools/telemetry/{__init__,events,parser,metrics,evidence}.py`
- Modify: `device_detection/firmware_events.py`, `device_detection/evidence.py`, `fota_metrics.py` and `installed_rf.Capture`, which merge into this package.

**Interfaces (produced):**
- `Event` is a TypedDict with keys `source`, `role`, `name`, `host_time`, `host_monotonic`, `firmware_time | None`, `session | None` and `fields`.
- `parse_fota_line(line, ...) -> Event | None` and `parse_legacy_line(...)` are separate parsers, one per namespace.
- `EvidenceWriter(run_dir)` appends JSONL, writes a `summary.json` containing git rev, contract fingerprint, artifact digest, hardware identity, exit status and outcome, and refuses an existing `run_dir`.

- [ ] Write the failing tests:
  - `test_fota_and_legacy_namespaces_distinct`
  - `test_evidence_dir_never_overwritten`
  - `test_summary_has_fingerprint_no_key`, which greps the output for key hex
  - `test_durations_use_monotonic`
- [ ] Run them red, implement, run them green. Run the gate. Commit: `refactor(telemetry): one event envelope and evidence writer`.

### Task 10: Diagnostics isolation (Migration H)

**Files:**
- Create the packages:
  - `tools/diagnostics/arq` gets `arq_trial.py` and `debug_protocol_ack_nack.py`.
  - `tools/diagnostics/rf` gets `rf_proof.py`, `rf_stress/` and `installed_rf.py` when that module is diagnostic-only.
  - `tools/diagnostics/chat` gets `lora_chat/`.
  - `tools/diagnostics/boot` gets `receiver_boot.py` and `boot_analysis.py`.
  - `tools/diagnostics/rca` gets `rca/`.
- Modify: `mise.toml` tasks (`debug_protocol_ACK_NACK`, `lora_chat`, `rf_stress`) and the scripts/docs that call `python -m tools.<old>`. Old module paths keep a 3-line `runpy` shim until Task 11.

- [ ] Do one package per commit. For each one:
  - `git mv` the module and its tests to `tests/unit/diagnostics/...`.
  - Replace imports of moved shared code (HEX, hardware, telemetry, contract) with the public capability.
  - Fix ruff and mypy in the moved files only. Exclusions are not allowed.
  - Run that package's tests, `tach check` and the existing mise task with `--help`.
- [ ] Split the god modules along real seams. The candidate seams are listed below; Task 0's inventory confirms them before any split.
  - `rf_proof.py` (4180 lines) splits into `diagnostics/rf/{proof,cli}.py`. Its HEX, avrdude and capture code is replaced by `firmware`, `hardware` and `telemetry`.
  - `arq_trial.py` (2786) splits into `diagnostics/arq/{trial,cli}.py`.
  - `gate1_live.py` (1691) splits into `diagnostics/rca/{gate1_live,cli}.py`.
- [ ] Add `tests/architecture/test_layers.py::test_fota_does_not_import_diagnostics`, which tach already covers, plus an `ast` double-check.
- [ ] Commit per package: `refactor(diagnostics): isolate <name>`.

### Task 11: Unified CLI, migration of entry points and legacy removal (Migrations I and J)

**Files:**
- Modify: `tools/cli.py`, which carries the command groups `contract`, `firmware`, `hardware`, `security`, `storage`, `fota`, `diagnostics` and `quality`; `mise.toml`; `scripts/**`; `README.md`; and the docs commands.
- Keep: `tools/config/platformio_generate.py` and `tools/config/fota_boot_gate.py`, which are the SCons entry points. They are trimmed to call `tools.contract` and `tools.integrations.platformio`, and `platformio.ini` paths stay valid.
- Delete: each shim and the empty legacy module, only when `grep -rn "<module>" tools tests scripts mise.toml platformio.ini docs *.md` returns nothing. Record each deletion with its evidence in `tools-inventory.md`.

- [ ] Write `tests/integration/test_cli_surface.py`. It asserts that `python -m tools --help` lists the 8 groups, that each mise task's command resolves (`--help` exit 0), and that hardware-mutating commands without `--approval` exit non-zero with "approval".
- [ ] Run it red, implement, run it green. Run the gate. Commit: `feat(cli): single typer entry point; remove proven-dead legacy modules`.

### Task 12: Debt burn-down to zero and final verification (Migration K)

- [ ] Fix the remaining ruff errors package by package, without blanket `noqa`. Each kept suppression carries its rule code and a reason. Remove the `legacy` tach group once it is empty.
- [ ] Run `mypy --strict tools tests` with zero errors. There is no global `ignore_missing_imports`.
- [ ] Run the full gate:
  - `mise run lint:python`
  - `mise run quality:check`
  - `mise run check:ssot`
  - `mise run test:fota`
  - `mise run build:fota`, comparing flash bytes and manifest SHAs with Task 0
  - `mise run test:fota:all`
  - POC `uv run pytest -q`
  - `generate.py --export-rca ../SENIOR_PROJECT_RCA --check`
- [ ] Write `docs/verification/tools-refactor-report.md` with deliverables 1–18:
  - Mermaid diagrams for module architecture, dependency direction, firmware preparation, auth and provisioning, hardware boundaries, the HIL sequence and the migration stages
  - A before/after metrics table using measured values only
  - A STAR summary
  - Every item labelled VERIFIED, NOT VERIFIED, BLOCKED or FAILED
- [ ] Commit: `docs: tools refactor report with measured results`.

## Verification (end to end)

- Run offline: the `quality:check`, SSOT, native and AVR tasks from Task 12.
- Run `python -m tools firmware prepare .pio/build/receiver_fota/firmware.hex --role receiver` and confirm the manifest sha256 equals `build:fota`'s.
- Run `python -m tools fota plan --updates 2` and confirm it shows A(2000)→B(200)→A(2000).
- Run `mise run test:fota:hil -- dry-run` and confirm the plan prints with zero writes.
- Hardware campaigns (A→B→A, then 10 cycles) stay BLOCKED_HARDWARE until the user authorises the specific targets and ranges.

## Out of scope

- Anti-rollback and high-water.
- Protocol, FSM or storage format changes.
- New transports, pydantic in tools, pyelftools, DI frameworks or a backend.
- Real flash, fuse, SD or RF operations.
