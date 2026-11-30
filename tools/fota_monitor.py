"""Live monitoring: connect to the selected boards, render every line, always release them."""

from collections.abc import Callable

from tools.adapters.capture import Capture
from tools.device_detection.firmware_events import CapturedLine, parse_fota
from tools.fota_render import Renderer

FOREVER = 10.0**9
INTERRUPTED = 130


def sink_for(renderer: Renderer) -> Callable[[CapturedLine], None]:
    """Route typed firmware events and raw lines to the renderer."""

    def deliver(line: CapturedLine) -> None:
        event = parse_fota(line)
        if event is None:
            renderer.raw(line)
        else:
            renderer.event(event)

    return deliver


def watch(
    capture: Capture, roles: tuple[str, ...], seconds: float | None, *, reset: bool = False
) -> int:
    """Stream ``roles`` until the deadline or Ctrl+C; a lost board raises OSError."""
    try:
        for role in roles:
            capture.connect(role, reset=reset)
        capture.wait(lambda: False, FOREVER if seconds is None else seconds)
    except KeyboardInterrupt:
        return INTERRUPTED
    finally:
        for role in roles:
            capture.close(role)
    return 0
