"""Ordered offline gate: every step runs, every result is recorded, any failure fails the gate."""

import json
import os
import shutil
import subprocess
import sys
import time
from dataclasses import asdict, dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
REPORT = ROOT / "artifacts/quality"
UV = ["uv", "run", "--locked", "--no-sync"]
PY = [*UV, "python", "-m", "tools"]
PY_MODULE = [*UV, "python", "-m", "tools.quality.analysis"]
PYTHON_PATHS = ["tools", "tests"]
FIRST_PARTY_CPP = (
    "src",
    "tests/fota",
    "stable_lib/lora",
    "stable_lib/avr128da28",
    "stable_lib/core",
)
# The gate never touches the published artifact set or its write-once Golden.
# The formal model lives in the upstream reference; POC_ROOT overrides the sibling checkout.
POC_ROOT = Path(os.environ.get("POC_ROOT", ROOT.parent / "POC_protocol_FOTA"))
STATIC_ANALYSIS = ("tidy", "analyzer", "iwyu", "lizard", "duplication", "docs")
SCRATCH = {"FOTA_ARTIFACTS_DIR": str(REPORT / "fota")}
CPP_SUFFIXES = (".h", ".cpp")
GENERATED_CPP = "avr128da28_generated_layout.h"
VENDORED = "/pt/"


@dataclass(frozen=True)
class Step:
    """One named command of the gate."""

    name: str
    argv: list[str]
    env: dict[str, str] | None = None


@dataclass(frozen=True)
class Result:
    """Outcome of one step; ``log`` is relative to the report directory."""

    name: str
    argv: list[str]
    exit_code: int
    seconds: float
    log: str

    @property
    def passed(self) -> bool:
        """Return whether the step exited zero."""
        return self.exit_code == 0


def cpp_files() -> list[str]:
    """Tracked first-party C++ files subject to formatting and analysis."""
    tracked = subprocess.check_output(  # noqa: S603 -- fixed argv, no shell
        ["git", "ls-files", *FIRST_PARTY_CPP],  # noqa: S607 -- git from PATH
        cwd=ROOT,
        text=True,
    )
    return sorted(
        path
        for path in tracked.splitlines()
        if path.endswith(CPP_SUFFIXES) and not path.endswith(GENERATED_CPP) and VENDORED not in path
    )


def lint_steps() -> list[Step]:
    """Read-only style, format and type checks."""
    return [
        Step("ruff", [*UV, "ruff", "check", *PYTHON_PATHS]),
        Step("ruff-format", [*UV, "ruff", "format", "--check", *PYTHON_PATHS]),
        Step("mypy", [*UV, "mypy"]),
        Step("clang-format", ["clang-format", "--dry-run", "--Werror", *cpp_files()]),
        Step("tach", [*UV, "tach", "check"]),
        *(Step(name, [*PY_MODULE, name]) for name in STATIC_ANALYSIS),
    ]


def test_steps() -> list[Step]:
    """Host C++ tests with sanitizers, then Python tests."""
    return [
        Step("host-tests", [*PY, "test", "--host-only"]),
        Step("pytest", [*UV, "pytest", "-q"]),
    ]


def check_steps() -> list[Step]:
    """The complete gate, cheapest and most fundamental first."""
    return [
        Step("contract", [*PY, "contract", "check"]),
        Step("generate", [*PY, "generate", "--check"]),
        Step("architecture", [*UV, "python", "tools/validate_repo_isolation.py"]),
        Step("build", [*PY, "build"], SCRATCH),
        Step("images", [*PY_MODULE, "images"], SCRATCH),
        *lint_steps(),
        Step("host-tests", [*PY, "test", "--host-only", "--artifacts"], SCRATCH),
        Step("pytest", [*UV, "pytest", "-q"]),
        Step("tla", ["bash", str(POC_ROOT / "formal/tla/check.sh"), "Small"]),
    ]


def run(steps: list[Step]) -> list[Result]:
    """Run every step sequentially, logging output; never stop at the first failure."""
    REPORT.mkdir(parents=True, exist_ok=True)
    shutil.rmtree(REPORT / "fota", ignore_errors=True)
    results = []
    for step in steps:
        log = f"{step.name}.log"
        started = time.monotonic()
        with (REPORT / log).open("w") as stream:
            try:
                code = subprocess.run(  # noqa: S603 -- fixed argv, no shell
                    step.argv,
                    cwd=ROOT,
                    env={**os.environ, **(step.env or {})},
                    stdout=stream,
                    stderr=subprocess.STDOUT,
                    check=False,
                ).returncode
            except OSError as error:
                stream.write(f"{error}\n")
                code = 127
        result = Result(step.name, step.argv, code, round(time.monotonic() - started, 1), log)
        print(f"{'PASS' if result.passed else 'FAIL'} {step.name} ({result.seconds}s)", flush=True)
        results.append(result)
    (REPORT / "report.json").write_text(
        json.dumps({"results": [asdict(result) for result in results]}, indent=2) + "\n"
    )
    return results


def exit_code(results: list[Result]) -> int:
    """Return 0 only when every step passed."""
    failed = [result.name for result in results if not result.passed]
    if failed:
        print("FAILED: " + ", ".join(failed), file=sys.stderr)
    return int(bool(failed))
