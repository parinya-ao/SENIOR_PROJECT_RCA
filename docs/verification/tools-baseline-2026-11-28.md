# Tools refactor baseline (2026-11-28)

Measured on branch `refactor/canonical-contract` at `f25c316`, before any tools
refactor change. Commands are run from the repository root.

| Metric | Value | Command / method |
|---|---:|---|
| Python source files in `tools/` | 59 | `rglob('*.py')`, excluding `__pycache__` |
| Source lines (non-blank, non-comment) | 20928 | same scan |
| Largest module | `tools/rf_proof.py`, 3937 SLOC | same scan |
| CLI parsers | 19 argparse + 1 Typer app | `ArgumentParser(` / `typer.Typer(` count |
| Import cycles among `tools.*` | 0 | Tarjan SCC over `ast` imports |
| `Any` occurrences | 278 | regex `\bAny\b` |
| Functions without return annotation | 6 | `ast` scan |
| `type: ignore` occurrences | 14 | text count |
| `noqa` occurrences | 31 | text count |
| Ruff violations | 851 | `uv run --locked --no-sync ruff check tools tests --statistics` |
| Ruff format violations | 0 | `ruff format --check tools tests` |
| Mypy errors | 1 (`tools/sender/main.py`: `intelhex` untyped) | `uv run --locked --no-sync mypy` |
| Tach violations | not measurable: no `tach.toml` | `ls tach.toml` |
| Tests passed / failed / skipped | 513 / 0 / 6 (322 subtests passed) | `uv run --locked --no-sync pytest -q` |
| HEX parsers | 2: strict `firmware_identity._parse_ihex`; `intelhex` in `sender/main.py` | grep |
| Configuration authorities | 9 files in `config/`: canonical `config.toml` + `constraint.toml`, plus 7 legacy sources | `ls config` |
| `mise run build:fota` | PASS | see sizes below |
| `mise run check:ssot` | FAIL (pre-existing): `fota_ssot` requires `PIN_MAPPING_AUDIT.md`, deleted by `f25c316` | `fota_config.py --check` and `generate_lora_config.py --check` pass |

## AVR sizes (`mise run build:fota`)

| Environment | Flash bytes | RAM bytes |
|---|---:|---:|
| receiver_fota_golden | 70982 | 5574 |
| receiver_fota | 71084 | 5667 |
| receiver_fota_v2 | 71084 | 5667 |
| sender_fota | 48168 | 2952 |
| receiver_fota_boot | 21684 | 1073 |

`artifacts/fota/manifest.json` file SHA-256 prefixes (regression oracle):
app 0 bin `17df758e3fec`, app 1 bin `d4ed87eb077d`, app 2 bin `c13f1e4eb751`,
boot hex `a68ee82e8528`.

## Hardcoded legacy geometry found

- `tools/receiver_boot.py:22-40`: `PAGE_SIZE=512`, `FLASH_SIZE=131072`,
  `APP_START=0x5800`, `_REVIEWED_BOOTSIZE=44`.
- `tools/boot_analysis.py:71`: `--application-start` default `0x5800`.
- `tools/rf_proof.py:1472`: `analyze(output, 0x5800)`.
- `tools/rca/analyze.py:326`: `131072`.
- `tools/fota_media.py:8`, `tools/config/fota_config.py:16`: sector `512`.
- `tools/fota_hil.py:38-39`: fuse offsets 7/8.

The 0x5800 / BOOTSIZE 44 layout is the historical raw-MVP diagnostic layout.
It is not the current Receiver contract (BOOT 48 pages, APP_START 0x6000).

## Not run at baseline

No hardware, RF, SD, fuse or flash operation was run.
