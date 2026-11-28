# Tools module inventory (2026-11-28)

Baseline inventory for the tools hexagonal refactor
(`docs/superpowers/plans/2026-11-28-tools-hexagonal.md`). Side effects detected
by imports: `serial` = pyserial, `subproc` = subprocess, `fs` = file writes.
DELETE is never assigned without zero-reference evidence; deletions are appended
below with that evidence as they happen.

| Module | Responsibility | Side effects | Class | Target / note |
|---|---|---|---|---|
| `tools/__init__.py` | Repository command-line tools. | - | KEEP | package root |
| `tools/arq_trial.py` | Command-driven physical ARQ trials; integrity checks do not prove phys | subproc,fs | MOVE | diagnostics/arq; split CLI from trial logic |
| `tools/boot_analysis.py` | Conservative reachable-control-flow audit of an AVR Flash backup (no t | subproc | MOVE | diagnostics/boot; 0x5800 default -> contract.diagnostics.legacy_boot |
| `tools/bootstrap/get-platformio.py` |  | - | KEEP | vendored PlatformIO bootstrap, excluded from lint |
| `tools/config/__init__.py` | Project configuration validation and generation tools. | - | KEEP | shim package for PlatformIO/mise entry points |
| `tools/config/application_config.py` | Generate application policy without touching protected hardware output | fs | EXTRACT | reads application.toml -> contract |
| `tools/config/arq_config.py` | Strict ARQ experiment settings and board C generated from authoritativ | - | EXTRACT | reads arq_test.toml -> contract.diagnostics |
| `tools/config/fota_artifacts.py` | Build and independently verify the AVR FOTA artifact set. | subproc,fs | EXTRACT | image_bytes/inspect_elf -> firmware; build orchestration stays |
| `tools/config/fota_boot_gate.py` | PlatformIO post-link FOTA section and vector checks. | - | KEEP | SCons post-link hook; delegates to firmware.adapters.avr_elf |
| `tools/config/fota_config.py` | Render FOTA constants from config/config.toml. | fs | EXTRACT | loader/fingerprint/render -> contract; file stays as CLI shim |
| `tools/config/fota_ssot.py` | Check FOTA configuration contracts and inventory tracked Markdown cons | subproc,fs | MOVE | quality/ssot |
| `tools/config/generate_lora_config.py` | Validate the LoRa inputs and generate deterministic firmware and host  | fs | EXTRACT | reads lora_system/radio_915 -> contract |
| `tools/config/platformio_generate.py` | PlatformIO pre-build validation and deterministic generation. | fs | KEEP | SCons pre-build hook; must stay stdlib-only |
| `tools/config/validate_lora_ssot.py` | Strict diagnostic configuration validation; physical inventory is not  | fs | MERGE | into contract validation |
| `tools/debug_protocol_ack_nack.py` | Production LoRa DATA/ACK/NACK checkpoints with physical UPDI and RF ev | fs | MOVE | diagnostics/arq |
| `tools/detect_devices.py` | Detect USB-attached AVR device roles without assigning roles by USB pa | subproc | MOVE | hardware/discovery CLI |
| `tools/device_detection/__init__.py` | USB and UPDI device-role detection. | - | MOVE | hardware |
| `tools/device_detection/evidence.py` | Evidence models for the device detector. | - | MERGE | telemetry/evidence + core/identity |
| `tools/device_detection/firmware_events.py` | Parse the structured UART events shared by the chat and stress tools. | - | MERGE | telemetry/parser |
| `tools/device_detection/firmware_identity.py` | Strict firmware identity framing and readback fingerprint comparison. | - | EXTRACT | _parse_ihex is THE strict HEX parser -> firmware/adapters/intel_hex |
| `tools/device_detection/flash_layout.py` | Classify AVR DA fuse-selected Flash regions without granting write acc | fs | MOVE | hardware/domain (fuse classification) |
| `tools/device_detection/hardware_registry.py` | Load the reviewed bench enrollment without probing or assigning live a | - | MOVE | hardware; reads current_hardware.toml -> hardware/enrollment.toml |
| `tools/device_detection/output.py` | Stable text and JSON representations for detection results. | - | MOVE | hardware CLI output |
| `tools/device_detection/role_detector.py` | Classify devices only from current, role-bearing evidence. | - | MOVE | hardware/discovery |
| `tools/device_detection/updi_probe.py` | Explicit, bounded UPDI probes through the repository's upditerm tool. | subproc | MOVE | hardware/adapters/updi |
| `tools/device_detection/usb_inventory.py` | Enumerate USB serial adapters without attaching roles to USB topology. | subproc | MOVE | hardware/adapters/usb |
| `tools/fota_hil.py` | Run the enrolled AVR FOTA campaign, with a no-I/O dry run by default. | subproc,fs | EXTRACT | campaign -> fota; avrdude -> hardware; SD -> storage; key -> security |
| `tools/fota_media.py` | Validate shared SD geometry and encode authenticated factory metadata. | - | EXTRACT | SD layout/journal -> storage; golden_key/image_header -> security |
| `tools/fota_metrics.py` | Summarize observed FOTA timing and independently captured LED edges. | - | MERGE | telemetry/metrics |
| `tools/fota_validation.py` | Run and record the offline FOTA acceptance checks. | subproc,fs | KEEP | offline acceptance runner (mise test:fota:all) |
| `tools/installed_rf.py` | Run the installed SRAM-only DATA/ACK and controlled DATA/NACK bench. | - | MOVE | diagnostics/rf; Capture -> telemetry |
| `tools/lora_chat/__init__.py` | Interactive tools for observing the installed LoRa bench firmware. | - | MOVE | diagnostics/chat |
| `tools/lora_chat/__main__.py` | Run the LoRa interactive console as a Python module. | - | MOVE | diagnostics/chat |
| `tools/lora_chat/cli.py` | Typer entry point and prompt-safe interactive LoRa bench console. | - | MOVE | diagnostics/chat |
| `tools/lora_chat/echo_trials.py` | Run the bounded physical Echo acceptance trials through the production | fs | MOVE | diagnostics/chat |
| `tools/lora_chat/errors.py` | Small typed error factory used at the CLI's external boundaries. | - | MOVE | diagnostics/chat |
| `tools/lora_chat/prepare_echo_deployment.py` | Build and package a reversible laboratory Echo replacement without wri | fs | MOVE | diagnostics/chat |
| `tools/lora_chat/protocol.py` | Parse the existing LoRa firmware events without creating radio evidenc | - | MOVE | diagnostics/chat |
| `tools/lora_chat/session.py` | Bounded host-side message queue and evidence-backed session journal. | fs | MOVE | diagnostics/chat |
| `tools/lora_chat/transport.py` | Adapter for the repository's verified UPDI monitors and RF bench runne | fs | MOVE | diagnostics/chat |
| `tools/production_bench.py` | Build and prepare the two production images for the physical LoRa debu | fs | MOVE | diagnostics/arq (bench image prep) |
| `tools/rca/__init__.py` | Read-only tools for inspecting archived RCA evidence. | - | MOVE | diagnostics/rca |
| `tools/rca/analyze.py` | Read-only, bounded RCA of archived reverse-raw/standby evidence. JSON  | - | MOVE | diagnostics/rca |
| `tools/rca/errata_audit.py` | Offline supplement: SX127x counter limitations and conditional link bu | - | MOVE | diagnostics/rca |
| `tools/rca/gate1.py` | Offline Gate 1 evidence assessment. This module never opens a device. | - | MOVE | diagnostics/rca |
| `tools/rca/gate1_live.py` | One-shot, bounded Gate 1 recorder around the existing UPDI Monitor cla | serial,subproc,fs | MOVE | diagnostics/rca |
| `tools/rca/updi_idle_control.py` | Read-only 15-second UPDI idle control; does not issue an application c | fs | MOVE | diagnostics/rca |
| `tools/receiver_boot.py` | Prepare a one-page Receiver boot repair. No hardware writes in prepara | subproc,fs | EXTRACT | avrdude/snapshot -> hardware; legacy 0x5800/44 -> diagnostics/boot |
| `tools/rf_proof.py` | Run host/build proof and keep hardware stages behind explicit gates. | subproc,fs | EXTRACT | HEX/avrdude/capture -> shared capabilities; rest -> diagnostics/rf |
| `tools/rf_stress/__init__.py` | Isolated, explicitly invoked LoRa RF stress-test tools. | - | MOVE | diagnostics/rf |
| `tools/rf_stress/__main__.py` | Run the dedicated LoRa RF stress-test CLI. | - | MOVE | diagnostics/rf |
| `tools/rf_stress/event_capture.py` | Read timestamped monitor journals without relabeling buffered events a | - | MOVE | diagnostics/rf |
| `tools/rf_stress/metrics.py` | Calculate reliability metrics from assessed, correlated test cases. | - | MOVE | diagnostics/rf |
| `tools/rf_stress/payload_generator.py` | Create deterministic, length-bounded application payloads for RF cases | - | MOVE | diagnostics/rf |
| `tools/rf_stress/protocol_adapter.py` | Parse firmware events and assess captured protocol behavior without a  | - | MOVE | diagnostics/rf |
| `tools/rf_stress/runner.py` | Build reproducible, host-only plans for the isolated LoRa RF stress su | fs | MOVE | diagnostics/rf |
| `tools/rf_stress/status.py` | Shared terminal result names for assessed RF stress cases. | - | MOVE | diagnostics/rf |
| `tools/sender/main.py` |  | - | REPLACE | ad-hoc intelhex script -> firmware service (only mypy error) |
| `tools/validate_repo_isolation.py` | Reject build and source references that escape this repository. | subproc | MOVE | quality/isolation |

## Legacy config consumers (baseline)

Seven non-canonical sources in `config/`: `application.toml`, `arq_test.toml`,
`lora_system.toml`, `radio_915.toml`, `rf_stress.toml`, `current_hardware.toml`
(hardware enrollment, not config), `lora_chat.json`.

## Deletions

- `tools/sender/main.py` (2026-11-28): zero references in Python, mise, scripts, PlatformIO, tests or docs (grep over repo excluding vendored/.pio); it hardcoded an absolute path and was the only `intelhex` user. Replaced by `python -m tools firmware inspect`. `intelhex` dropped from `pyproject.toml`.
