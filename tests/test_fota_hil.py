"""Test the FOTA campaign evidence boundary without hardware."""

from pathlib import Path


from tools.fota_metrics import led_observations


def test_independent_led_edges_capture_idle_tolerance_and_update_jitter(tmp_path: Path) -> None:
    """Measure absolute sensor edge intervals against the configured LED profile."""
    path = tmp_path / "sensor.csv"
    path.write_text(
        "version,phase,edge_ns\n2,idle,10000000\n2,idle,220000000\n"
        "2,update,1000000000\n2,update,1230000000\n"
    )
    got = led_observations(path, 2, 200)
    assert got["idle"]["status"] == "PASS"
    assert got["idle"]["max_deviation_ms"] == 10
    assert got["update"]["max_deviation_ms"] == 30
