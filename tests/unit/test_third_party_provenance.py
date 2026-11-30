"""Vendored firmware libraries carry upstream provenance and are not duplicated in stable_lib."""

import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
LIBRARIES = ROOT / "third_party" / "libraries"
REQUIRED = ("name", "url", "revision", "license", "license_file", "patches")
SOURCE_SUFFIXES = {".c", ".cpp", ".h"}
EXPECTED = {"fatfs", "sha256"}


def _libraries() -> list[Path]:
    if not LIBRARIES.is_dir():
        return []
    return sorted(path for path in LIBRARIES.iterdir() if path.is_dir())


def _manifest(library: Path) -> dict[str, object]:
    return tomllib.loads((library / "UPSTREAM.toml").read_text(encoding="utf-8"))


def test_expected_libraries_are_vendored() -> None:
    """FatFs and SHA-256 live under third_party/libraries."""
    assert {library.name for library in _libraries()} == EXPECTED


@pytest.mark.parametrize("library", _libraries(), ids=lambda path: path.name)
def test_manifest_pins_upstream(library: Path) -> None:
    """Each library names its upstream, pinned revision, license and local patches."""
    manifest = _manifest(library)
    assert all(manifest.get(key) for key in REQUIRED[:-1]), manifest
    assert isinstance(manifest["patches"], list)
    assert (library / str(manifest["license_file"])).is_file()
    for patch in manifest["patches"]:
        assert (library / str(patch)).is_file()


def test_no_vendored_source_is_duplicated_in_stable_lib() -> None:
    """First-party libraries never carry a second copy of a vendored source file."""
    vendored = {
        path.name
        for library in _libraries()
        for path in library.rglob("*")
        if path.suffix in SOURCE_SUFFIXES
    }
    first_party = {
        path.name for path in (ROOT / "stable_lib").rglob("*") if path.suffix in SOURCE_SUFFIXES
    }
    assert vendored
    assert not vendored & first_party
