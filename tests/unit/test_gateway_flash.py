"""Flashing the Gateway is digest-gated, serial-bound and page-scoped."""

from pathlib import Path
from typing import Any

import pytest

from tools import fota_hil

SERIAL = bytes(range(1, 17))
ROW: dict[str, Any] = {
    "build_id": "b" * 64,
    "write_range": [0, 122880],
    "flash_region": [0, 130048],
    "files": {"hex": {"file": "sender.hex", "sha256": "a" * 64}},
}


def test_plan_binds_image_range_and_gateway_serial() -> None:
    """Any change of image, range or board changes the approval."""
    base = fota_hil.digest(fota_hil.gateway_flash_plan(ROW, SERIAL))
    other_image = {**ROW, "files": {"hex": {"file": "x.hex", "sha256": "c" * 64}}}
    assert base != fota_hil.digest(fota_hil.gateway_flash_plan(other_image, SERIAL))
    assert base != fota_hil.digest(
        fota_hil.gateway_flash_plan({**ROW, "write_range": [0, 4096]}, SERIAL)
    )
    assert base != fota_hil.digest(fota_hil.gateway_flash_plan(ROW, bytes(16)))


def test_wrong_approval_writes_nothing(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """The programmer is never reached without the exact digest."""
    monkeypatch.setattr(fota_hil, "gateway_program", lambda *_a, **_k: pytest.fail("wrote"))
    with pytest.raises(PermissionError):
        fota_hil.flash_gateway(print, ROW, SERIAL, "wrong", tmp_path)


def test_exact_approval_programs_the_gateway(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The exact digest reaches the page-scoped programmer once."""
    calls: list[str] = []
    monkeypatch.setattr(
        fota_hil, "gateway_program", lambda _e, row, _f: calls.append(row["build_id"])
    )
    approval = fota_hil.digest(fota_hil.gateway_flash_plan(ROW, SERIAL))
    fota_hil.flash_gateway(print, ROW, SERIAL, approval, tmp_path)
    assert calls == [ROW["build_id"]]
