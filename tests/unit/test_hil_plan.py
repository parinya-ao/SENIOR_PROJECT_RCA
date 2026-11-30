"""Approval digests bind exact plans; provisioning and monitor plans stay read-only unless asked."""

from argparse import Namespace
from pathlib import Path

import pytest

from tools import fota_hil
from tools.adapters.avrdude import Snapshot
from tools.hil_app import monitor_plan

KEY = bytes(range(32))


def test_userrow_actions_write_only_erased_keys_and_reject_foreign_ones() -> None:
    """An erased USERROW is provisioned, a matching one is kept, any other content blocks."""
    erased = b"\xff" * 32
    assert fota_hil.userrow_actions({"gateway": erased, "receiver": KEY}, KEY) == ["gateway"]
    assert fota_hil.userrow_actions({"gateway": KEY, "receiver": KEY}, KEY) == []
    with pytest.raises(ValueError, match="receiver USERROW"):
        fota_hil.userrow_actions({"gateway": erased, "receiver": bytes(32)}, KEY)


def test_monitor_reset_changes_the_approval_digest() -> None:
    """Approving a receive-only attach never authorizes a reset."""
    assert fota_hil.digest(monitor_plan(reset=True)) != fota_hil.digest(monitor_plan())


def test_session_approval_covers_read_only_plans_of_the_enrolled_pair() -> None:
    """One session digest authorizes diagnostics for the enrolled boards and nothing else."""
    pair = {"gateway": "aa" * 16, "receiver": "bb" * 16}
    session = fota_hil.session_plan(pair)
    fota_hil.authorize_session(fota_hil.digest(session), {"writes": []}, pair)
    with pytest.raises(PermissionError):
        fota_hil.authorize_session(fota_hil.digest(session), {"writes": [[0, 512]]}, pair)
    other = {"gateway": "aa" * 16, "receiver": "cc" * 16}
    with pytest.raises(PermissionError):
        fota_hil.authorize_session(fota_hil.digest(session), {"writes": []}, other)


def test_a_plans_own_digest_still_authorizes_it() -> None:
    """A session is an addition to exact-plan approval, not a replacement."""
    plan: dict[str, list[object]] = {"writes": []}
    fota_hil.authorize_session(fota_hil.digest(plan), plan, {"gateway": "aa", "receiver": "bb"})


def _gateway_bench(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, userrow: bytes) -> list[str]:
    """Stub the Gateway reads; return the list that records writes."""
    key_file = tmp_path / "fota.key"
    key_file.write_bytes(KEY)
    key_file.chmod(0o600)
    snapshot = Snapshot(b"\x1e\x97\x0a", bytes(16), b"\x00" * 8, b"\xff" * 8, b"\x01" * 16, b"\xff")
    writes: list[str] = []
    monkeypatch.setattr(fota_hil, "read_snapshot", lambda *_a, **_k: snapshot)
    monkeypatch.setattr(fota_hil, "enrolled_fuses", lambda _role: b"\x01" * 16)
    monkeypatch.setattr(fota_hil, "_read_userrow", lambda *_a: userrow)
    monkeypatch.setattr(fota_hil, "_write_userrows", lambda _e, _k, _s, roles: writes.extend(roles))
    return writes


def _prepare(tmp_path: Path) -> tuple[list[str], str]:
    lines: list[str] = []
    args = Namespace(mode=fota_hil.PREPARE_PROVISION, approval=None, key_file=tmp_path / "fota.key")
    fota_hil.provision_gateway(lambda _n, _s, text: lines.append(text), args)
    return lines, next(t.split()[-1] for t in lines if t.startswith("Approval digest"))


def test_provision_gateway_prepare_prints_digest_without_writing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Prepare mode only reports the digest that binds the USERROW write."""
    writes = _gateway_bench(monkeypatch, tmp_path, b"\xff" * 32)
    _, approval = _prepare(tmp_path)
    assert len(approval) == 64
    assert writes == []


def test_provision_gateway_applies_only_with_the_exact_digest(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A wrong digest is refused; the right one writes the erased USERROW once."""
    writes = _gateway_bench(monkeypatch, tmp_path, b"\xff" * 32)
    _, approval = _prepare(tmp_path)
    args = Namespace(mode="provision", approval="0" * 64, key_file=tmp_path / "fota.key")
    with pytest.raises(PermissionError):
        fota_hil.provision_gateway(lambda *_a: None, args)
    assert writes == []
    args.approval = approval
    fota_hil.provision_gateway(lambda *_a: None, args)
    assert writes == ["gateway"]


def test_provision_gateway_refuses_a_foreign_key(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A USERROW holding other data is never overwritten."""
    writes = _gateway_bench(monkeypatch, tmp_path, bytes(32))
    args = Namespace(mode=fota_hil.PREPARE_PROVISION, approval=None, key_file=tmp_path / "fota.key")
    with pytest.raises(ValueError, match="different key"):
        fota_hil.provision_gateway(lambda *_a: None, args)
    assert writes == []


def test_provision_gateway_is_a_noop_when_the_key_is_present(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """An already provisioned Gateway needs no write."""
    writes = _gateway_bench(monkeypatch, tmp_path, KEY)
    _, approval = _prepare(tmp_path)
    args = Namespace(mode="provision", approval=approval, key_file=tmp_path / "fota.key")
    fota_hil.provision_gateway(lambda *_a: None, args)
    assert writes == []
