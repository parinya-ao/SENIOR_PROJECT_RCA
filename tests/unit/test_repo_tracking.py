"""Repository hygiene: no source the build or the tests use may be git-ignored."""

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SOURCE_SUFFIXES = {".c", ".cpp", ".h", ".hpp", ".ini", ".json", ".py", ".toml"}
SCRATCH_PARTS = {"__pycache__", ".automation", ".pio"}


def _ignored_sources() -> list[str]:
    listing = subprocess.run(
        [
            "/usr/bin/git",
            "ls-files",
            "--others",
            "--ignored",
            "--exclude-standard",
            "--",
            "src",
            "stable_lib",
            "third_party",
            "lab",
            "tests",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.splitlines()
    return [
        name
        for name in listing
        if Path(name).suffix in SOURCE_SUFFIXES and not SCRATCH_PARTS & set(Path(name).parts)
    ]


def test_build_and_test_sources_are_not_git_ignored() -> None:
    """Fail when a source file used by the build or tests is hidden by .gitignore."""
    assert _ignored_sources() == []
