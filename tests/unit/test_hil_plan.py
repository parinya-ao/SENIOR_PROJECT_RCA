"""Approval digests bind exact plans; provisioning and monitor plans stay read-only unless asked."""

import pytest

from tools import fota_hil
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
