"""Ordered offline gate: every step runs, every result is shown, any failure fails the gate."""

import os
import shutil
import subprocess
import sys
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from tools.adapters.commands import Command, Emit, run_command, terminal_emit

ROOT = Path(__file__).resolve().parents[2]
SCRATCH_DIR = ROOT / "artifacts/quality/fota"
TAIL_LINES = 400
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
SCRATCH = {"FOTA_ARTIFACTS_DIR": str(SCRATCH_DIR)}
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
    """Outcome of one step."""

    name: str
    argv: list[str]
    exit_code: int
    seconds: float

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


def _run_step(step: Step, emit: Emit) -> Result:
    tail: deque[tuple[str, str]] = deque(maxlen=TAIL_LINES)

    def remember(_: str, stream: str, line: str) -> None:
        tail.append((stream, line))

    started = time.monotonic()
    command = Command(step.name, step.argv, None, env=step.env or {}, cwd=ROOT)
    outcome = run_command(command, remember)
    result = Result(step.name, step.argv, outcome.code, round(time.monotonic() - started, 1))
    verdict = "PASS" if result.passed else "FAIL"
    emit("gate", "stdout", f"{verdict} {step.name} ({result.seconds}s)")
    for stream, line in () if result.passed else tail:
        emit(step.name, stream, line)
    return result


def run(steps: list[Step], emit: Emit = terminal_emit) -> list[Result]:
    """Run every step sequentially; show one line per pass and the output of each failure."""
    shutil.rmtree(SCRATCH_DIR, ignore_errors=True)
    return [_run_step(step, emit) for step in steps]


@dataclass(frozen=True)
class OfflineResult:
    """A fresh in-memory gate verdict bound to the artifact digest it ran against."""

    passed: bool
    manifest_sha256: str
    failed: tuple[str, ...]


def offline_result(digest: Callable[[], str], emit: Emit = terminal_emit) -> OfflineResult:
    """Run the whole offline gate and bind its verdict to the artifact digest."""
    before = digest()
    failed = tuple(result.name for result in run(check_steps(), emit) if not result.passed)
    if digest() != before:
        failed = (*failed, "artifacts-changed-during-gate")
    return OfflineResult(not failed, before, failed)


def exit_code(results: list[Result]) -> int:
    """Return 0 only when every step passed."""
    failed = [result.name for result in results if not result.passed]
    if failed:
        print("FAILED: " + ", ".join(failed), file=sys.stderr)
    return int(bool(failed))
