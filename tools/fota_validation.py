"""Run and record the offline FOTA acceptance checks."""

import hashlib
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path
from typing import Any

from tools.config.fota_artifacts import ARTIFACTS, ROOT

EVIDENCE = ARTIFACTS / "offline"
UV = ["uv", "run", "--locked", "--no-sync"]
PYTHON = sys.executable
FAILURE = "FAIL"
LTO_FLAG = "-flto"
REQUIRED_FLAGS = {"-Werror", "-std=gnu++17"}
SUPPRESSED_WARNINGS = "-w"
FOTA_PATH = "fota"
TIDY = ["mise", "exec", "conda:clang-tools@23.1.6", "--", "clang-tidy-23"]
APP = "receiver_fota"
BOOT = "receiver_fota_boot"
GATEWAY = "sender_fota"


def _run(name: str, argv: list[str], *, required: bool = True) -> dict[str, Any]:
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    log = EVIDENCE / f"{name}.log"
    with log.open("w") as stream:
        try:
            status = subprocess.run(  # noqa: S603
                argv, cwd=ROOT, stdout=stream, stderr=subprocess.STDOUT, check=False
            ).returncode
        except OSError as exc:
            stream.write(f"{exc}\n")
            status = 127
    print(f"{'PASS' if status == 0 else 'FAIL'} {name} exit={status}", flush=True)
    return {"command": argv, "exit_code": status, "required": required, "log": log.name}


def _source_scope() -> tuple[list[str], list[str]]:
    changed = subprocess.check_output(
        ["git", "diff", "--name-only", "fcbdfaa"],  # noqa: S607
        cwd=ROOT,
        text=True,
    ).splitlines()
    new = subprocess.check_output(
        ["git", "ls-files", "--others", "--exclude-standard"],  # noqa: S607
        cwd=ROOT,
        text=True,
    ).splitlines()
    cpp = sorted(
        path
        for path in {*changed, *new}
        if Path(path).suffix in (".h", ".cpp") and path.startswith(("src/", "tests/"))
    )
    py = sorted(
        str(path.relative_to(ROOT))
        for folder in ("tools", "tools/config", "tests")
        for path in (ROOT / folder).glob("*fota*.py")
    )
    return cpp, py


def _stack_frames() -> bool:
    database = ROOT / "compile_commands.json"
    previous = database.read_bytes() if database.exists() else None
    destination = EVIDENCE / "stack"
    destination.mkdir(exist_ok=True)
    try:
        for environment in (APP, BOOT, GATEWAY):
            unit_dir = destination / environment
            unit_dir.mkdir(exist_ok=True)
            result = _run(
                f"stack-db-{environment}", ["pio", "run", "-e", environment, "-t", "compiledb"]
            )
            if result["exit_code"]:
                return False
            rows = json.loads(database.read_text())
            units = [
                row
                for row in rows
                if row["file"].startswith("src/") and environment in row["output"]
            ]
            if not units:
                return False
            for row in units:
                source = Path(row["file"])
                argv = [flag for flag in shlex.split(row["command"]) if flag != LTO_FLAG]
                if not REQUIRED_FLAGS.issubset(argv) or SUPPRESSED_WARNINGS in argv:
                    msg = f"strict AVR FOTA flags missing for {source}"
                    raise ValueError(msg)
                obj = unit_dir / ("_".join(source.parts) + ".o")
                argv[argv.index("-o") + 1] = str(obj)
                result = _run(f"stack-{environment}-{source.stem}", argv)
                if result["exit_code"] or obj.with_suffix(".su").stat().st_size == 0:
                    return False
                obj.unlink()
        return True
    finally:
        if previous is None:
            database.unlink(missing_ok=True)
        else:
            database.write_bytes(previous)


def _tla() -> dict[str, Any]:
    tracked = subprocess.check_output(["git", "ls-files", "*.tla"], cwd=ROOT, text=True)  # noqa: S607
    specs = tracked.splitlines()
    if not specs:
        return {"status": "NOT_RUN", "reason": "no tracked TLA+ specification"}
    jar = os.environ.get("TLA2TOOLS_JAR")
    if not jar or not Path(jar).is_file():
        return {"status": "NOT_RUN", "reason": "TLA2TOOLS_JAR is unavailable", "sources": specs}
    checks = [
        _run(f"tla-{Path(spec).stem}", ["java", "-cp", jar, "tlc2.TLC", spec]) for spec in specs
    ]
    return {
        "status": "FAIL" if any(row["exit_code"] for row in checks) else "PASS",
        "checks": checks,
    }


def _checks() -> dict[str, dict[str, Any]]:
    cpp, py = _source_scope()
    fota_cpp = [path for path in cpp if path.startswith("src/") and FOTA_PATH in path]
    portable = [
        str(path.relative_to(ROOT)) for path in sorted((ROOT / "src/shared/fota").glob("*.cpp"))
    ] + [
        "src/receiver/bootloader/fota_boot.cpp",
        "src/receiver/fota_receiver.cpp",
        "src/sender/fota_sender.cpp",
    ]
    resource_dir = subprocess.check_output(
        ["mise", "exec", "clang@23.1.6", "--", "clang", "-print-resource-dir"],  # noqa: S607
        cwd=ROOT,
        text=True,
    ).strip()
    includes = [
        "-std=c++17",
        f"-resource-dir={resource_dir}",
        "-Igenerated",
        "-Isrc",
        "-Iinclude",
        "-Istable_lib",
        "-Istable_lib/core",
        "-Istable_lib/crc",
        "-Istable_lib/avr128da28",
        "-Istable_lib/sha256",
    ]
    required = {
        "generated_fota": [PYTHON, "tools/config/fota_config.py", "--check"],
        "generated_lora": [PYTHON, "tools/config/generate_lora_config.py", "--check"],
        "ssot": [PYTHON, "-m", "tools.config.fota_ssot"],
        "architecture": [PYTHON, "tools/validate_repo_isolation.py"],
        "sanitizers_and_real_bins": ["bash", "scripts/quality/fota_tests.sh", "--artifacts"],
        "pytest": [*UV, "pytest", "-q"],
        "mypy": [*UV, "mypy"],
        "ruff_fota": [*UV, "ruff", "check", *py],
        "ruff_format_fota": [*UV, "ruff", "format", "--check", *py],
        "clang_format_fota": ["clang-format", "--dry-run", "--Werror", *cpp],
        "clang_tidy_fota": [*TIDY, *portable, "--", *includes],
        "lizard_fota": ["lizard", "-w", "-C", "15", *fota_cpp],
    }
    results = {name: _run(name, command) for name, command in required.items()}
    results["ruff_repository"] = _run(
        "ruff_repository", [*UV, "ruff", "check", "tools", "tests"], required=False
    )
    results["ruff_format_repository"] = _run(
        "ruff_format_repository",
        [*UV, "ruff", "format", "--check", "tools", "tests"],
        required=False,
    )
    results["cpp_repository"] = _run(
        "cpp_repository", ["bash", "scripts/quality/check_cpp.sh"], required=False
    )
    return results


def main() -> int:
    """Build all campaign images and produce the acceptance record used by HIL."""
    build = _run("strict_avr_builds", ["bash", "scripts/quality/fota_build.sh", "--campaigns"])
    manifest = ARTIFACTS / "manifest.json"
    results = {"strict_avr_builds": build}
    stack_ok = False
    if build["exit_code"] == 0:
        stack_ok = _stack_frames()
        results.update(_checks())
    tla = _tla()
    passed = stack_ok and all(
        not row["exit_code"] or not row["required"] for row in results.values()
    )
    report = {
        "status": "PASS" if passed and tla["status"] != FAILURE else "FAIL",
        "manifest_sha256": hashlib.sha256(manifest.read_bytes()).hexdigest()
        if manifest.exists()
        else None,
        "avr_stack_frames": "PASS" if stack_ok else "FAIL",
        "tla": tla,
        "checks": results,
    }
    (ARTIFACTS / "offline.json").write_text(json.dumps(report, indent=2) + "\n")
    _run("hil_dry_run", [PYTHON, "-m", "tools.fota_hil"])
    print(f"Offline FOTA {report['status']} ({ARTIFACTS / 'offline.json'})")
    return int(report["status"] == FAILURE)


if __name__ == "__main__":
    raise SystemExit(main())
