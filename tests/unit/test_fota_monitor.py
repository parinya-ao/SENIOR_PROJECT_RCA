"""Monitoring streams both boards live and fails when evidence is lost."""

import sys
from collections.abc import Callable, Iterator
from io import StringIO

import pytest
from rich.console import Console

from tools.adapters import capture as capture_module
from tools.adapters.capture import Capture
from tools.fota_monitor import sink_for, watch
from tools.fota_render import Level, Renderer

BUILD = "ab" * 32


@pytest.fixture(autouse=True)
def quick_shutdown(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Keep child teardown fast in tests."""
    monkeypatch.setattr(capture_module, "TERMINATE_WAIT_S", 0.3)
    yield


def launcher(script: str) -> Callable[[str, bool], list[str]]:
    """Run ``script`` in place of the UPDI terminal."""
    return lambda _port, _reset: [sys.executable, "-u", "-c", script]


def renderer() -> tuple[Renderer, StringIO]:
    """A renderer on a plain buffer at TRACE."""
    buffer = StringIO()
    return Renderer(
        Console(file=buffer, force_terminal=False, width=200), Level.TRACE, "monitor"
    ), buffer


def test_both_boards_are_rendered_with_roles_while_running() -> None:
    """Lines of both ports appear with their role labels."""
    out, buffer = renderer()
    script = (
        "import time\n"
        f"print('[RECEIVER] FOTA_READY {BUILD}', flush=True)\n"
        "print('[GATEWAY] FOTA_READY ' + '" + BUILD + "', flush=True)\n"
        "time.sleep(30)\n"
    )
    capture = Capture({"gateway": "g", "receiver": "r"}, sink_for(out), launcher=launcher(script))
    assert watch(capture, ("gateway", "receiver"), 1.5) == 0
    text = buffer.getvalue()
    assert "FOTA_READY" in text
    assert "SENDER" in text
    assert "RECEIVER" in text


def test_a_monitor_that_exits_is_not_a_clean_run() -> None:
    """Losing a board mid-run is an error, never a quiet success."""
    out, _ = renderer()
    capture = Capture({"gateway": "g"}, sink_for(out), launcher=launcher("print('x')"))
    with pytest.raises(OSError, match="monitor disconnected"):
        watch(capture, ("gateway",), 5.0)


def test_children_are_released_after_the_run() -> None:
    """No monitor survives watch()."""
    out, _ = renderer()
    capture = Capture(
        {"gateway": "g"}, sink_for(out), launcher=launcher("import time; time.sleep(30)")
    )
    watch(capture, ("gateway",), 0.5)
    assert capture.monitors == {}


def test_reset_is_requested_from_the_launcher_only_when_asked() -> None:
    """A plain watch never resets; a reset watch passes reset to every launch."""
    seen: list[bool] = []

    def spy(_port: str, reset: bool) -> list[str]:
        seen.append(reset)
        return [sys.executable, "-u", "-c", "import time; time.sleep(30)"]

    out, _ = renderer()
    capture = Capture({"gateway": "g"}, sink_for(out), launcher=spy)
    watch(capture, ("gateway",), 0.3)
    watch(capture, ("gateway",), 0.3, reset=True)
    assert seen == [False, True]
