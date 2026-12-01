"""Keep every test off the real USB bench: live board discovery is always stubbed."""

import pytest

from tools.adapters import board_discovery
from tools.device_detection.board_identity import BoardAssignment
from tools.device_detection.evidence import DeviceRole

FAKE_PORTS = {DeviceRole.GATEWAY: "/dev/ttyUSB7", DeviceRole.TRACKER: "/dev/ttyUSB2"}


@pytest.fixture(autouse=True)
def _no_live_discovery(monkeypatch: pytest.MonkeyPatch) -> None:
    """Replace the per-process discovery with a fixed pair; discovery tests call discover()."""
    monkeypatch.setattr(board_discovery, "live", lambda: BoardAssignment(dict(FAKE_PORTS), (), ()))
    monkeypatch.setattr(
        board_discovery,
        "discover",
        lambda *_a, **_k: BoardAssignment(
            {DeviceRole.TRACKER: FAKE_PORTS[DeviceRole.TRACKER]}, (), ()
        ),
    )
