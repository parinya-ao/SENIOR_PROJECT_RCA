"""Serial framing and capture integrity: partial lines, bad bytes, overflow, generations."""

import sys
import time
from itertools import pairwise
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from tools.adapters import capture
from tools.adapters.capture import Capture, CaptureLimits
from tools.device_detection.firmware_events import CapturedLine, StreamKind, frame_lines

PYTHON = sys.executable
LIMIT = 16


def _reference(data: bytes, limit: int) -> tuple[list[tuple[bytes, bool]], bytes]:
    *complete, rest = data.split(b"\n")
    stripped = [line.removesuffix(b"\r") for line in complete]
    lines = [(line[:limit], len(line) > limit) for line in stripped]
    return lines, rest[: limit + 2]


@given(
    data=st.binary(max_size=200),
    cuts=st.lists(st.integers(min_value=0, max_value=200), max_size=8),
    limit=st.integers(min_value=1, max_value=40),
)
def test_framing_is_independent_of_chunk_boundaries(
    data: bytes, cuts: list[int], limit: int
) -> None:
    """However the bytes arrive, the same lines come out."""
    points = sorted({min(cut, len(data)) for cut in cuts} | {0, len(data)})
    lines: list[tuple[bytes, bool]] = []
    buffer = b""
    for start, end in pairwise(points):
        framed, buffer = frame_lines(buffer, data[start:end], limit)
        lines.extend(framed)
    assert (lines, buffer) == _reference(data, limit)


def test_overlong_line_is_truncated_and_flagged() -> None:
    """A runaway line cannot grow the buffer; it is cut and marked."""
    lines, rest = frame_lines(b"", b"x" * 100 + b"\nshort\n", 10)
    assert lines == [(b"x" * 10, True), (b"short", False)]
    assert rest == b""


def test_raw_capture_preserves_both_child_streams(received: list[CapturedLine]) -> None:
    """Framing limits and decoding cannot discard bytes from the saved evidence."""
    out = b"[GATEWAY] " + b"a" * 128 + b"\r\n"
    err = b"last error\xff"
    raw: dict[StreamKind, bytearray] = {}
    cap = Capture(
        {"gateway": "fake"},
        received.append,
        CaptureLimits(line_limit=LIMIT),
        _script(f"import sys; sys.stdout.buffer.write({out!r}); sys.stderr.buffer.write({err!r})"),
        raw_sink=lambda _role, kind, data: raw.setdefault(kind, bytearray()).extend(data),
    )
    cap.connect("gateway")
    assert cap.close("gateway") == 0
    assert raw == {StreamKind.STDOUT: out, StreamKind.STDERR: err}
    assert any(line.truncated for line in received)


def test_runaway_partial_line_stays_bounded() -> None:
    """Without a newline the buffered remainder never exceeds limit + 2 bytes."""
    _, rest = frame_lines(b"", b"y" * 10_000, 10)
    assert len(rest) == 12


def _script(body: str) -> Callable[[str, bool], list[str]]:
    def launch(_port: str, _reset: bool) -> list[str]:
        return [PYTHON, "-u", "-c", body]

    return launch


@pytest.fixture(autouse=True)
def quick_termination(monkeypatch: pytest.MonkeyPatch) -> None:
    """Do not wait seconds for sleeping fake children to be signalled."""
    monkeypatch.setattr(capture, "TERMINATE_WAIT_S", 0.3)


@pytest.fixture
def received() -> list[CapturedLine]:
    """Lines delivered to the sink."""
    return []


def _capture(
    body: str, received: list[CapturedLine], limits: CaptureLimits | None = None
) -> Capture:
    return Capture(
        {"gateway": "fake", "receiver": "fake"},
        received.append,
        limits or CaptureLimits(),
        _script(body),
    )


@pytest.fixture
def open_captures() -> Iterator[list[Capture]]:
    """Close every capture a test opened so no child survives."""
    created: list[Capture] = []
    yield created
    for item in created:
        for role in ("gateway", "receiver"):
            item.close(role)


def _lines(received: list[CapturedLine], stream: StreamKind = StreamKind.STDOUT) -> list[str]:
    return [line.text for line in received if line.stream is stream]


def test_lines_are_delivered_with_stream_label_and_generation(
    received: list[CapturedLine], open_captures: list[Capture]
) -> None:
    """Stdout and stderr stay separate and carry the connection generation."""
    body = "import sys; print('[GATEWAY] out'); print('oops', file=sys.stderr)"
    cap = _capture(body, received)
    open_captures.append(cap)
    cap.connect("gateway")
    assert cap.wait(lambda: "oops" in _lines(received, StreamKind.STDERR), 5)
    assert cap.wait(lambda: "[GATEWAY] out" in _lines(received), 5)
    assert {line.generation for line in received if line.stream is StreamKind.STDOUT} == {1}
    assert [line.sequence for line in received] == sorted(line.sequence for line in received)


def test_invalid_utf8_is_counted_not_fatal(
    received: list[CapturedLine], open_captures: list[Capture]
) -> None:
    """A corrupt byte becomes a replacement character and is reported."""
    cap = _capture("import sys; sys.stdout.buffer.write(b'[GATEWAY] caf\\xe9\\n')", received)
    open_captures.append(cap)
    cap.connect("gateway")
    assert cap.wait(lambda: any("caf" in line.text for line in received), 5)
    (line,) = [item for item in received if "caf" in item.text]
    assert (line.decode_errors, line.partial) == (1, False)


def test_unterminated_tail_is_flagged_partial_at_eof(
    received: list[CapturedLine], open_captures: list[Capture]
) -> None:
    """Bytes left when the child exits are reported as a partial line."""
    cap = _capture("import sys; sys.stdout.write('[GATEWAY] half')", received)
    open_captures.append(cap)
    cap.connect("gateway")
    with pytest.raises(OSError, match="monitor disconnected"):
        cap.wait(lambda: False, 5)
    assert [line.partial for line in received if line.text == "[GATEWAY] half"] == [True]
    assert cap.integrity("gateway").partial_lines == 1


def test_queue_overflow_invalidates_the_capture(
    received: list[CapturedLine], open_captures: list[Capture], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Lost lines make every later wait fail instead of silently passing."""
    monkeypatch.setattr(capture, "PUT_TIMEOUT", 0.02)
    body = "print('[GATEWAY] x\\n' * 2000); import time; time.sleep(30)"
    cap = _capture(body, received, CaptureLimits(queue_size=4))
    open_captures.append(cap)
    cap.connect("gateway")
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and not cap.integrity("gateway").overflowed:
        time.sleep(0.02)
    integrity = cap.integrity("gateway")
    assert integrity.overflowed
    assert integrity.drops > 0
    with pytest.raises(OSError, match="capture overflow"):
        cap.wait(lambda: True, 1)


def test_reconnect_starts_a_new_generation_and_ignores_stale_lines(
    received: list[CapturedLine], open_captures: list[Capture]
) -> None:
    """Output of the previous connection never counts as fresh."""
    cap = _capture("print('[GATEWAY] hello'); import time; time.sleep(30)", received)
    open_captures.append(cap)
    cap.connect("gateway")
    assert cap.wait(lambda: "[GATEWAY] hello" in _lines(received), 5)
    marker = cap.sequence
    cap.connect("gateway")
    assert cap.wait(lambda: len([t for t in _lines(received) if t == "[GATEWAY] hello"]) == 2, 5)
    assert {line.generation for line in received if line.text == "[GATEWAY] hello"} == {1, 2}
    assert cap.fresh_lines("gateway", 0) == ["[GATEWAY] hello"]
    assert cap.fresh_lines("gateway", marker) == ["[GATEWAY] hello"]


def test_command_byte_reaches_the_child(
    received: list[CapturedLine], open_captures: list[Capture]
) -> None:
    """A host command is written once and echoed back by the child."""
    body = "import sys; c = sys.stdin.read(1); print('[GATEWAY] got ' + c)"
    cap = _capture(body, received)
    open_captures.append(cap)
    cap.connect("gateway")
    since = cap.send("gateway", "?")
    assert cap.wait(lambda: cap.fresh_lines("gateway", since) == ["[GATEWAY] got ?"], 5)
    assert any(line.stream is StreamKind.HOST and line.text == "?" for line in received)


def test_close_reaps_the_child_and_its_group(
    received: list[CapturedLine], open_captures: list[Capture]
) -> None:
    """Closing leaves no process behind."""
    body = "import os; print(os.getpid(), flush=True); import time; time.sleep(60)"
    cap = _capture(body, received)
    open_captures.append(cap)
    cap.connect("gateway")
    assert cap.wait(lambda: any(line.text.isdigit() for line in received), 5)
    pid = int(next(line.text for line in received if line.text.isdigit()))
    assert cap.close("gateway") is not None
    time.sleep(0.2)
    assert not Path(f"/proc/{pid}").exists() or "Z" in Path(f"/proc/{pid}/status").read_text()
    assert cap.close("gateway") is None


def test_history_is_bounded_and_eviction_is_reported(
    received: list[CapturedLine], open_captures: list[Capture]
) -> None:
    """Old lines are dropped from memory, and asking for them fails loudly."""
    body = "for i in range(50): print('[GATEWAY] n', i)"
    cap = _capture(body, received, CaptureLimits(history=10))
    open_captures.append(cap)
    cap.connect("gateway")
    with pytest.raises(OSError, match="monitor disconnected"):
        cap.wait(lambda: False, 5)
    assert len(cap.history) == 10
    with pytest.raises(OSError, match="capture history"):
        cap.fresh_lines("gateway", 0)
