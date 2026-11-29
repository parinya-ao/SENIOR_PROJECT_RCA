"""Metrics come only from observed events; what was not observed is UNAVAILABLE."""

from tools.device_detection.evidence import DeviceRole
from tools.device_detection.firmware_events import CapturedLine, StreamKind, parse_fota
from tools.fota_metrics import UNAVAILABLE, StreamingMetrics

SECOND = 1_000_000_000


def feed(metrics: StreamingMetrics, role: DeviceRole, at_ns: int, text: str) -> None:
    """Parse one captured line and observe it."""
    event = parse_fota(CapturedLine(role, 1, 1, at_ns, StreamKind.STDOUT, text))
    assert event is not None
    metrics.observe(event)


def test_nothing_observed_is_unavailable_not_zero() -> None:
    """A metric with no instrumentation behind it is not reported as zero."""
    report = StreamingMetrics().snapshot(fragments=4)
    assert report.send_rounds is None
    assert report.retransmissions is None
    assert report.transfer_ns is None
    assert report.render()["send_rounds"] == UNAVAILABLE


def test_rounds_and_retransmissions_come_from_observed_send_actions() -> None:
    """Retransmissions are observed rounds beyond the expected fragments."""
    metrics = StreamingMetrics()
    for _ in range(5):
        feed(metrics, DeviceRole.GATEWAY, 0, "[S] 03 0001")
    report = metrics.snapshot(fragments=4)
    assert (report.send_rounds, report.retransmissions) == (5, 1)


def test_fewer_rounds_than_fragments_is_not_a_negative_retransmission() -> None:
    """Retransmissions never go below zero."""
    metrics = StreamingMetrics()
    feed(metrics, DeviceRole.GATEWAY, 0, "[S] 03 0001")
    assert metrics.snapshot(fragments=4).retransmissions == 0


def test_phase_durations_use_host_arrival_times() -> None:
    """Transfer and install durations are differences of host arrival marks."""
    metrics = StreamingMetrics()
    feed(metrics, DeviceRole.GATEWAY, 1 * SECOND, "[GATEWAY] FOTA_START 00000001")
    feed(metrics, DeviceRole.GATEWAY, 11 * SECOND, "[GATEWAY] FOTA_INSTALL_REQUEST")
    feed(metrics, DeviceRole.TRACKER, 24 * SECOND, f"[RECEIVER] FOTA_READY {'ab' * 32}")
    report = metrics.snapshot(fragments=1)
    assert (report.transfer_ns, report.install_ns) == (10 * SECOND, 13 * SECOND)


def test_failure_classes_are_counted_separately() -> None:
    """Rejections, timeouts and exhausted retries are distinct counts."""
    metrics = StreamingMetrics()
    for text in ("[R] 18 0001", "[R] 18 0002", "[R] 1A 0003", "[S] 08 0004", "[R] 20 0005"):
        feed(metrics, DeviceRole.TRACKER, 0, text)
    report = metrics.snapshot(fragments=1)
    assert (report.page_nacks, report.page_timeouts) == (2, 1)
    assert (report.retry_exhausted, report.software_resets) == (1, 1)


def test_parser_errors_and_poll_statistics_are_reported() -> None:
    """Unknown ordinals and malformed lines are counted; poll maxima are the largest seen."""
    metrics = StreamingMetrics()
    feed(metrics, DeviceRole.GATEWAY, 0, "[S] FF 0001")
    feed(metrics, DeviceRole.GATEWAY, 0, "[GATEWAY] FOTA_START zz")
    feed(metrics, DeviceRole.TRACKER, 0, "[RECEIVER] FOTA_METRICS 00000010 00000020 0001")
    feed(metrics, DeviceRole.TRACKER, 0, "[RECEIVER] FOTA_METRICS 00000008 00000040 0003")
    report = metrics.snapshot(fragments=1)
    assert report.parser_errors == 2
    assert (report.poll_max_us, report.log_max_us, report.log_drops) == (16, 64, 3)
