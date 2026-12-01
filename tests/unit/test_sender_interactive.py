"""Interactive upload: select one image, confirm once, run the existing transfer."""

import hashlib
import json
import logging
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Self

import pytest

from tools import sender
from tools.firmware.artifacts import MANIFEST_SCHEMA

SPARSE = ":0260000001029B\n:016004000398\n:00000001FF\n"
SESSION = "00000011"
# SPARSE normalises to 5 bytes at 0x6000; the Gateway echoes its size, version and CRC-32.
PAYLOAD_CRC = "E5FE8E03"


def _frames(*, tail: list[str] | None = None) -> list[list[str]]:
    result = ["VERIFIED", SESSION, f"{5:08X}", f"{1:08X}", PAYLOAD_CRC]
    return [
        ["GET", "00000001", "00000000", "00000005"],
        ["STAGE", "starting"],
        ["START", SESSION],
        ["PAGE", "00000005", "00000000", "0000003C"],
        ["STAGE", "wait-result", SESSION],
        tail or result,
    ]


class ScriptedUart:
    """Plays back Gateway frames; records what the host wrote."""

    constructed = 0

    def __init__(self, frames: list[list[str]], readiness: str = "READY") -> None:
        """Queue frames and fix the readiness the handshake reports."""
        self.frames, self.readiness = list(frames), readiness
        self.sent: list[tuple[str, ...]] = []

    def __enter__(self) -> Self:
        """Enter the fake connection."""
        type(self).constructed += 1
        return self

    def __exit__(self, *_: object) -> None:
        """Leave the fake connection."""

    def handshake(self, _serial: bytes) -> str:
        """Report the scripted readiness."""
        return self.readiness

    def write(self, command: str, *fields: str) -> None:
        """Record a host frame."""
        self.sent.append((command, *fields))

    def read(self) -> list[str]:
        """Return the next Gateway frame."""
        return self.frames.pop(0)


def _row(folder: Path, name: str, version: int) -> dict[str, object]:
    data = SPARSE.encode()
    (folder / name).write_bytes(data)
    entry = {"file": name, "sha256": hashlib.sha256(data).hexdigest()}
    return {"version": version, "files": {"hex": entry}}


@pytest.fixture
def artifacts(tmp_path: Path) -> Path:
    """A verified artifact folder holding golden (version 0) and version 1."""
    folder = tmp_path / "fota"
    folder.mkdir()
    manifest = {
        "schema_version": MANIFEST_SCHEMA,
        "applications": {
            "0": _row(folder, "golden.hex", 0),
            "1": _row(folder, "receiver-v1.hex", 1),
        },
        "boot": {"files": {}},
        "sender": {"files": {}},
    }
    (folder / "manifest.json").write_text(json.dumps(manifest))
    return folder


@pytest.fixture
def bench(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[ScriptedUart]]:
    """Fake the Gateway port; each test appends its UART to the returned list."""
    uarts: list[ScriptedUart] = []
    ScriptedUart.constructed = 0
    monkeypatch.setattr(sender, "port_for", lambda _role: "/dev/null")
    monkeypatch.setattr(sender, "port_unowned", lambda _port: True)
    monkeypatch.setattr(sender, "GatewayUart", lambda _port: uarts[0])
    yield uarts


def _answers(*replies: str | type[BaseException]) -> tuple[list[str], object]:
    prompts: list[str] = []
    queue = list(replies)

    def ask(prompt: str) -> str:
        prompts.append(prompt)
        reply = queue.pop(0)
        if isinstance(reply, type):
            raise reply
        return reply

    return prompts, ask


def _run(
    tmp_path: Path,
    artifacts: Path,
    *replies: str | type[BaseException],
    debug: bool = False,
    image: str | None = None,
) -> tuple[bool, list[str]]:
    log, _path = sender._logger(debug, tmp_path / "logs")
    prompts, ask = _answers(*replies)
    ok = sender._upload(log, ask, image, artifacts)  # type: ignore[arg-type]
    return ok, prompts


def test_menu_offers_receiver_images_without_golden(
    bench: list[ScriptedUart], artifacts: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Golden recovery is never an interactive choice."""
    bench.append(ScriptedUart(_frames()))
    sender_run = _run(tmp_path, artifacts, "1", "yes")
    out = capsys.readouterr().out
    assert sender_run[0]
    assert "1) receiver-v1.hex version=1" in out
    assert "golden" not in out


def test_one_selection_one_confirmation_installs(
    bench: list[ScriptedUart], artifacts: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Two prompts in total, then the existing transfer runs to a verified result."""
    uart = ScriptedUart(_frames())
    bench.append(uart)
    ok, _ = _run(tmp_path, artifacts, "1", "yes")
    out = capsys.readouterr().out
    assert ok
    assert out.count("Firmware validation PASS") == 1
    assert "approval=" in out
    assert f"installation verified session={SESSION}" in out
    assert out.rstrip().endswith("RESULT: SUCCESS")
    assert [frame for frame in uart.sent if frame[0] == "S"] == [
        ("S", "00000005", "00000001", PAYLOAD_CRC)
    ]


def test_debug_controls_stdout_not_the_log_file(
    bench: list[ScriptedUart], artifacts: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Frame trace is always in the file, and on stdout only with --debug."""
    bench.append(ScriptedUart(_frames()))
    _run(tmp_path, artifacts, "1", "yes")
    assert " RX GET " not in capsys.readouterr().out
    (logfile,) = (tmp_path / "logs").glob("*-upload.log")
    text = logfile.read_text()
    assert " RX GET " in text
    assert "link=uart" in text

    bench.clear()
    bench.append(ScriptedUart(_frames()))
    _run(tmp_path, artifacts, "1", "yes", debug=True)
    assert " RX GET " in capsys.readouterr().out


def test_stdout_is_plain_ascii_lines(
    bench: list[ScriptedUart], artifacts: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Another program parses stdout: no bar, carriage return or escape codes."""
    bench.append(ScriptedUart(_frames()))
    _run(tmp_path, artifacts, "1", "yes", debug=True)
    out = capsys.readouterr().out
    assert out.isascii()
    assert "\r" not in out
    assert "\x1b" not in out
    assert "[#" not in out
    for line in out.splitlines():
        assert re.match(r"^\[\d{2}:\d{2}\.\d{3}\] (DEBUG|INFO |ERROR) ", line), line


@pytest.mark.parametrize("reply", ["no", "", EOFError])
def test_declined_or_eof_confirmation_never_transfers(
    bench: list[ScriptedUart],
    artifacts: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    reply: str | type[BaseException],
) -> None:
    """Only the exact word yes starts the install."""
    uart = ScriptedUart(_frames())
    bench.append(uart)
    ok, _ = _run(tmp_path, artifacts, "1", reply)
    assert not ok
    assert "RESULT: CANCELLED" in capsys.readouterr().out
    assert not [frame for frame in uart.sent if frame[0] in {"S", "R"}]


@pytest.mark.parametrize("choice", ["x", "0", "9"])
def test_invalid_selection_refused_before_gateway(
    bench: list[ScriptedUart], artifacts: Path, tmp_path: Path, choice: str
) -> None:
    """A bad menu answer opens no UART."""
    bench.append(ScriptedUart(_frames()))
    with pytest.raises(ValueError, match="selection"):
        _run(tmp_path, artifacts, choice)
    assert ScriptedUart.constructed == 0


def test_tampered_hex_refused_before_gateway(
    bench: list[ScriptedUart], artifacts: Path, tmp_path: Path
) -> None:
    """A HEX edited after the build no longer matches the manifest."""
    bench.append(ScriptedUart(_frames()))
    with (artifacts / "receiver-v1.hex").open("a") as handle:
        handle.write("\n")
    with pytest.raises(ValueError, match="artifact mismatch"):
        _run(tmp_path, artifacts, "1", "yes")
    assert ScriptedUart.constructed == 0


def test_pending_gateway_refused_before_confirmation(
    bench: list[ScriptedUart], artifacts: Path, tmp_path: Path
) -> None:
    """The operator is never asked to confirm an install that cannot start."""
    bench.append(ScriptedUart(_frames(), readiness="PENDING"))
    log, _ = sender._logger(False, tmp_path / "logs")
    prompts, ask = _answers("1", "yes")
    with pytest.raises(ValueError, match="pending install"):
        sender._upload(log, ask, None, artifacts)  # type: ignore[arg-type]
    assert len(prompts) == 1


def test_image_option_skips_the_menu(
    bench: list[ScriptedUart], artifacts: Path, tmp_path: Path
) -> None:
    """--image names a manifest entry; golden is not one."""
    bench.append(ScriptedUart(_frames()))
    log, _ = sender._logger(False, tmp_path / "logs")
    prompts, ask = _answers("yes")
    assert sender._upload(log, ask, "receiver-v1.hex", artifacts)  # type: ignore[arg-type]
    assert len(prompts) == 1
    with pytest.raises(ValueError, match="image not in manifest"):
        sender._upload(log, ask, "golden.hex", artifacts)  # type: ignore[arg-type]


def test_failure_reports_stage_and_result(
    bench: list[ScriptedUart], artifacts: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A Gateway error keeps its exact stage, reason and retry count."""
    bench.append(ScriptedUart(_frames(tail=["ERROR", "page", "retries-exhausted", "00000003"])))
    ok, _ = _run(tmp_path, artifacts, "1", "yes")
    out = capsys.readouterr().out
    assert not ok
    assert "Gateway error: page retries-exhausted retries=3 last_confirmed=" in out
    assert "RESULT: FAILURE" in out


def test_legacy_subcommand_rejects_interactive_options(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """--debug and --image belong to the interactive mode only."""
    monkeypatch.setattr("sys.argv", ["sender", "--debug", "doctor"])
    with pytest.raises(SystemExit):
        sender.main()
    assert "interactive" in capsys.readouterr().err
    logging.getLogger("fota.upload").handlers.clear()
