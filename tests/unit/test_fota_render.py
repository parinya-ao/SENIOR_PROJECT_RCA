"""The terminal renderer is append-only, plain without a TTY, and honest about latency."""

from dataclasses import replace
from io import StringIO

from rich.console import Console

from tests.unit.test_fota_oracle import event
from tools.device_detection.evidence import DeviceRole
from tools.device_detection.firmware_events import CapturedLine, StreamKind
from tools.fota_render import Level, Renderer

BUILD = "cd" * 32
SECOND = 1_000_000_000


class Clock:
    """Deterministic nanosecond clock."""

    def __init__(self) -> None:
        """Start at zero."""
        self.now = 0

    def __call__(self) -> int:
        """Return the current fake time."""
        return self.now


def renderer(level: Level = Level.INFO) -> tuple[Renderer, StringIO, Clock]:
    """A renderer writing to a plain buffer."""
    buffer = StringIO()
    clock = Clock()
    console = Console(file=buffer, force_terminal=False, width=200)
    return Renderer(console, level, "happy_path", clock), buffer, clock


def test_session_event_line_shows_elapsed_level_role_and_fields() -> None:
    """The line follows the documented layout."""
    out, buffer, clock = renderer()
    clock.now = 2 * SECOND
    out.event(event("[GATEWAY] FOTA_START 0000002A", DeviceRole.GATEWAY))
    assert buffer.getvalue() == "[02.000s] INFO  SENDER   FOTA_START session=42\n"


def test_output_has_no_escape_sequences_and_keeps_brackets() -> None:
    """A non-terminal sink gets plain text; square brackets are not markup."""
    out, buffer, _ = renderer(Level.TRACE)
    out.raw(CapturedLine(DeviceRole.GATEWAY, 1, 1, 0, StreamKind.STDERR, "[red]boom[/red]"))
    text = buffer.getvalue()
    assert "\x1b" not in text
    assert "[red]boom[/red]" in text


def test_action_events_appear_only_at_debug_and_never_invent_a_page() -> None:
    """Page indices are not logged by the firmware, so they render UNAVAILABLE."""
    quiet, quiet_buffer, _ = renderer(Level.INFO)
    quiet.event(event("[S] 03 00A1", DeviceRole.GATEWAY))
    assert quiet_buffer.getvalue() == ""
    loud, loud_buffer, _ = renderer(Level.DEBUG)
    loud.event(event("[S] 03 00A1", DeviceRole.GATEWAY))
    assert "kSendRound" in loud_buffer.getvalue()
    assert "page=UNAVAILABLE" in loud_buffer.getvalue()


def test_failures_and_parser_errors_are_always_shown() -> None:
    """Quiet verbosity never hides a failure or an unparsed line."""
    out, buffer, _ = renderer(Level.INFO)
    out.event(event("[GATEWAY] FOTA_FAILED 00000007", DeviceRole.GATEWAY))
    out.event(event("[S] FF 0001", DeviceRole.GATEWAY))
    lines = buffer.getvalue().splitlines()
    assert lines[0].split()[1] == "FAIL"
    assert lines[1].split()[1] == "WARN"


def test_raw_lines_only_at_trace() -> None:
    """Plain device chatter is a TRACE detail."""
    line = CapturedLine(DeviceRole.TRACKER, 1, 1, 0, StreamKind.STDOUT, "boot chatter")
    info, info_buffer, _ = renderer(Level.INFO)
    info.raw(line)
    assert info_buffer.getvalue() == ""
    trace, trace_buffer, _ = renderer(Level.TRACE)
    trace.raw(line)
    assert "boot chatter" in trace_buffer.getvalue()


def test_status_line_carries_component_and_message() -> None:
    """Orchestrator checks use the same layout."""
    out, buffer, _ = renderer()
    out.status("PASS", "FUSE", "BOOTSIZE=0x30 CODESIZE=0x00")
    assert buffer.getvalue() == "[00.000s] PASS  FUSE     BOOTSIZE=0x30 CODESIZE=0x00\n"


def test_p95_latency_is_measured_from_receive_to_display() -> None:
    """Latency is the clock minus the line's arrival, summarized at the 95th percentile."""
    out, _, clock = renderer()
    assert out.p95_latency_ns() is None
    parsed = event("[GATEWAY] FOTA_INSTALL_REQUEST", DeviceRole.GATEWAY)
    arrived = replace(parsed, line=replace(parsed.line, received_ns=1000 * SECOND))
    for delay in range(1, 101):
        clock.now = 1000 * SECOND + delay
        out.event(arrived)
    assert out.p95_latency_ns() == 95


def test_raw_lines_redact_secret_fields_but_keep_public_hex() -> None:
    """A device echoing a key field is masked; build identifiers are not."""
    out, buffer, _ = renderer(Level.TRACE)
    secret = "a1" * 32
    out.raw(CapturedLine(DeviceRole.TRACKER, 1, 1, 0, StreamKind.STDOUT, f"key={secret}"))
    out.raw(CapturedLine(DeviceRole.TRACKER, 1, 2, 0, StreamKind.STDOUT, f"BUILD_ID={secret}"))
    text = buffer.getvalue()
    assert f"key={secret}" not in text
    assert "key=<redacted>" in text
    assert f"BUILD_ID={secret}" in text


def test_raw_lines_count_toward_latency_even_when_hidden() -> None:
    """Latency is measured for every received line, shown or not."""
    out, _, clock = renderer(Level.INFO)
    clock.now = 50
    out.raw(CapturedLine(DeviceRole.TRACKER, 1, 1, 0, StreamKind.STDOUT, "x"))
    assert out.p95_latency_ns() == 50
