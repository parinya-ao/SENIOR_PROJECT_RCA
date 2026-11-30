"""The unified CLI prepares firmware without touching hardware."""

import json
from pathlib import Path

from typer.testing import CliRunner

from tests.fixtures import hexbuilder
from tools.cli import app

RUNNER = CliRunner()
START = 0x6000
EXIT_REFUSED = 2


def _hex(tmp_path: Path, size: int) -> Path:
    path = tmp_path / "firmware.hex"
    path.write_text(hexbuilder.image({START + i: 0x5A for i in range(size)}))
    return path


def test_contract_check_reports_receiver_geometry() -> None:
    """`contract check` prints derived geometry as JSON."""
    result = RUNNER.invoke(app, ["contract", "check"])
    assert result.exit_code == 0, result.output
    report = json.loads(result.output)
    assert report["receiver"]["app_start"] == START
    assert report["receiver"]["bootsize_fuse"] == 0x30
    assert report["gateway"]["image_capacity"] == 78848


def test_firmware_inspect_prints_digest_and_pages(tmp_path: Path) -> None:
    """`firmware inspect` is read-only and reports derived image facts."""
    result = RUNNER.invoke(
        app, ["firmware", "inspect", str(_hex(tmp_path, 600)), "--role", "receiver"]
    )
    assert result.exit_code == 0, result.output
    report = json.loads(result.output)
    assert (report["start"], report["size"], report["page_count"]) == (START, 600, 2)
    assert len(report["sha256"]) == 64


def test_prepare_writes_bin_only_with_out(tmp_path: Path) -> None:
    """The .bin is optional and written atomically only when requested."""
    source = _hex(tmp_path, 600)
    plain = RUNNER.invoke(app, ["firmware", "prepare", str(source), "--role", "receiver"])
    assert plain.exit_code == 0
    assert not list(tmp_path.glob("*.bin"))
    out = tmp_path / "out"
    result = RUNNER.invoke(
        app, ["firmware", "prepare", str(source), "--role", "receiver", "--out", str(out)]
    )
    assert result.exit_code == 0, result.output
    assert (out / "firmware.bin").read_bytes() == bytes(600 * [0x5A])
    same = RUNNER.invoke(
        app, ["firmware", "prepare", str(source), "--role", "receiver", "--out", str(out)]
    )
    assert same.exit_code == 0
    changed = RUNNER.invoke(
        app,
        ["firmware", "prepare", str(_hex(tmp_path, 700)), "--role", "receiver", "--out", str(out)],
    )
    assert changed.exit_code == EXIT_REFUSED
    assert "overwrite" in changed.output
    assert (out / "firmware.bin").read_bytes() == bytes(600 * [0x5A])


def test_gateway_capacity_error_exit_code(tmp_path: Path) -> None:
    """A too-large image exits non-zero with the reason, never a traceback."""
    result = RUNNER.invoke(
        app, ["firmware", "inspect", str(_hex(tmp_path, 78849)), "--role", "gateway"]
    )
    assert result.exit_code == EXIT_REFUSED
    assert "capacity" in result.output
