"""The Sender finds the Gateway by AVR serial on whatever tty it appears."""

from pathlib import Path
from types import TracebackType
from typing import Self

import pytest

from tools import sender
from tools.device_detection.evidence import DeviceRole

SPARSE = ":0260000001029B\n:016004000398\n:00000001FF\n"


class FakeUart:
    """Records the port it was opened on and reports a ready Gateway."""

    opened: list[str] = []  # noqa: RUF012 -- shared recorder for one test module

    def __init__(self, port: str) -> None:
        """Remember the port."""
        self.opened.append(port)

    def __enter__(self) -> Self:
        """Enter the fake connection."""
        return self

    def __exit__(
        self, _t: type[BaseException] | None, _e: BaseException | None, _tb: TracebackType | None
    ) -> None:
        """Leave the fake connection."""

    def handshake(self, _serial: bytes) -> str:
        """Report a ready Gateway."""
        return "READY"


def test_doctor_uses_the_port_found_by_serial(monkeypatch: pytest.MonkeyPatch) -> None:
    """Whatever tty discovery reports is the tty that is opened."""
    FakeUart.opened.clear()
    monkeypatch.setattr(sender, "port_for", lambda role: "/dev/null")
    monkeypatch.setattr(sender, "port_unowned", lambda _port: True)
    monkeypatch.setattr(sender, "GatewayUart", FakeUart)
    monkeypatch.setattr("sys.argv", ["sender", "doctor"])
    assert sender.main() == 0
    assert FakeUart.opened == ["/dev/null"]


def test_doctor_fails_when_the_gateway_is_not_attached(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A Receiver-only bench stops before any UART is opened."""

    def absent(role: DeviceRole) -> str:
        msg = f"enrolled {role.value.lower()} board is not attached"
        raise OSError(msg)

    monkeypatch.setattr(sender, "port_for", absent)
    monkeypatch.setattr(sender, "GatewayUart", lambda *_: pytest.fail("UART was opened"))
    monkeypatch.setattr("sys.argv", ["sender", "doctor"])
    assert sender.main() == 1
    assert "gateway board is not attached" in capsys.readouterr().err


def test_dry_run_never_looks_for_hardware(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """The approval digest is offline and independent of what is attached."""
    image = tmp_path / "small.hex"
    image.write_text(SPARSE)
    monkeypatch.setattr(sender, "port_for", lambda _role: pytest.fail("discovery ran"))
    monkeypatch.setattr("sys.argv", ["sender", "send", str(image), "--version", "7"])
    assert sender.main() == 0
    assert "DRY RUN approval=" in capsys.readouterr().out
