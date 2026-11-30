"""Artifact publication rules that need no compiler."""

import hashlib
from pathlib import Path

import pytest

from tools.core.errors import FirmwareError
from tools.firmware import artifacts


def test_golden_is_write_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An existing Golden with another hash is refused; the same hash is accepted."""
    monkeypatch.setattr(artifacts, "ARTIFACTS", tmp_path)
    (tmp_path / artifacts.GOLDEN_FILE).write_bytes(b"golden")
    same = {"files": {"bin": {"sha256": hashlib.sha256(b"golden").hexdigest()}}}
    artifacts._golden(tmp_path / "work", same)
    other = {"files": {"bin": {"sha256": hashlib.sha256(b"other").hexdigest()}}}
    with pytest.raises(FirmwareError, match="Golden"):
        artifacts._golden(tmp_path / "work", other)


def test_campaign_below_two_updates_is_rejected() -> None:
    """The first update installs version 2; a smaller campaign has nothing to install."""
    with pytest.raises(FirmwareError, match="at least"):
        artifacts.build_set(1)
