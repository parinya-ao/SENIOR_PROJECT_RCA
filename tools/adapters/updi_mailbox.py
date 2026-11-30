"""Host port to the Gateway's SRAM mailbox: the production BlockLink behind a small interface."""

import importlib
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol

_DIR = Path(__file__).resolve().parents[2] / "third_party/upditerm"
LEGACY_POLL_SECONDS = 0.005
RESET_TIMEOUT_SECONDS = 2.0
RESET_POLL_SECONDS = 0.001


def _vendored(name: str) -> Any:
    """Import a vendored upditerm module once; the same module object serves every caller."""
    if str(_DIR) not in sys.path:
        sys.path.insert(0, str(_DIR))
    return importlib.import_module(name)


class TransportFailure(RuntimeError):
    """The UPDI link or the mailbox protocol failed; ``kind`` says which."""

    def __init__(self, kind: Literal["transport", "block", "recovery"], message: str) -> None:
        """Keep the failing layer next to the message."""
        super().__init__(message)
        self.kind = kind


@dataclass(frozen=True)
class Recovery:
    """What one canonical reset-and-resume observed."""

    halted: bool  # OCD stop-on-reset was seen (the expected state after every reset)
    resume_ms: float  # reset request until the core was running again
    operational_ms: float  # reset request until the mailbox answered


class MailboxPort(Protocol):
    """What the HIL checks need from the Gateway; fakes implement this in host tests."""

    def put(self, data: bytes, timeout: float = ...) -> None:
        """Deliver ``data`` to the firmware through the mailbox."""

    def get(self) -> bytes:
        """Collect the pending firmware line, or b'' when there is none."""

    def peek(self, offset: int, length: int) -> bytes:
        """Read mailbox bytes at ``offset``."""

    def poke(self, offset: int, value: int) -> None:
        """Write one mailbox byte at ``offset`` (fault injection)."""

    def reset(self, timeout: float = ...) -> Recovery:
        """Reset the target, resume the OCD-halted core and prove the mailbox is back."""

    def reattach(self) -> None:
        """Probe the mailbox again and switch block mode on."""

    def set_block(self, *, on: bool) -> None:
        """Switch between the mailbox and the legacy single-byte UART path."""

    def legacy_send(self, data: bytes) -> None:
        """Send bytes through the legacy path."""

    def legacy_recv(self, timeout: float) -> bytes:
        """Collect legacy-path bytes until ``timeout`` seconds pass."""

    def close(self) -> None:
        """Release the adapter."""


class UpdiMailbox:
    """A ``MailboxPort`` over an upditerm ``SerialUPDI`` session."""

    def __init__(self, serial: Any) -> None:
        """Wrap an attached session; ``serial.block`` must already hold a BlockLink."""
        self._serial = serial
        self._link = serial.block
        # The classes come from the modules that built the objects, so they match the raised ones.
        self._errors = (
            sys.modules[type(serial).__module__].TransportError,
            self._link.get.__globals__["BlockError"],
        )

    def _guard(self, action: Any, *args: Any) -> Any:
        try:
            return action(*args)
        except self._errors[1] as exc:
            raise TransportFailure("block", str(exc)) from exc
        except (self._errors[0], OSError) as exc:
            raise TransportFailure("transport", str(exc)) from exc

    def put(self, data: bytes, timeout: float = 5.0) -> None:
        """Deliver ``data`` to the firmware."""
        self._guard(self._link.put, data, timeout)

    def get(self) -> bytes:
        """Collect the pending firmware line."""
        return bytes(self._guard(self._link.get))

    def peek(self, offset: int, length: int) -> bytes:
        """Read mailbox bytes."""
        load = self._link.get.__globals__["ld_block"]
        return bytes(self._guard(load, self._link.updi, self._link.base + offset, length))

    def poke(self, offset: int, value: int) -> None:
        """Write one mailbox byte."""
        self._guard(self._link.updi.sts8, self._link.base + offset, value)

    def read_memory(self, address: int, length: int) -> bytes:
        """Read SRAM at an absolute address (a buffer the firmware published in a reply)."""
        load = self._link.get.__globals__["ld_block"]
        return bytes(self._guard(load, self._link.updi, address, length))

    def write_memory(self, address: int, data: bytes) -> None:
        """Write SRAM at an absolute address; the protocol on top checks the bytes with a CRC."""
        store = self._link.get.__globals__["st_block"]
        self._guard(store, self._link.updi, address, data)

    def reset(self, timeout: float = RESET_TIMEOUT_SECONDS) -> Recovery:
        """Reset once, resume the core halted by OCD stop-on-reset, wait for the mailbox.

        The only reset path of the HIL. Bounded by ``timeout``; never resets twice, so a
        firmware that does not come back is reported, not hidden.
        """
        updi = self._serial.updi
        names = sys.modules[type(self._serial).__module__]
        started = time.monotonic()
        deadline = started + timeout
        self._guard(self._serial.reset)
        halted = False
        while time.monotonic() < deadline and not halted:
            status = self._guard(updi.ldcs, names.ASI_OCD_STATUS)
            halted = bool(status & names.OCD_STOPPED)
            time.sleep(RESET_POLL_SECONDS)
        resumed = time.monotonic()
        if halted:
            self._guard(self._serial.recv1, False)  # recv1 runs a stopped core
        while time.monotonic() < deadline:
            try:
                self.reattach()
                break
            except OSError, TransportFailure:
                time.sleep(RESET_POLL_SECONDS)
        else:
            msg = f"mailbox not operational {timeout:.1f}s after reset (halted={halted})"
            raise TransportFailure("recovery", msg)
        if self._guard(updi.ldcs, names.ASI_OCD_STATUS) & names.OCD_STOPPED:
            msg = "core halted again after resume"
            raise TransportFailure("recovery", msg)
        done = time.monotonic()
        return Recovery(halted, (resumed - started) * 1000.0, (done - started) * 1000.0)

    def reattach(self) -> None:
        """Probe again (the base is re-read, never cached) and enable block mode."""
        self._serial.block = None
        self._guard(self._serial.attach_block, True)
        if self._serial.block is None:
            msg = "Gateway firmware publishes no mailbox"
            raise OSError(msg)
        self._link = self._serial.block

    def set_block(self, *, on: bool) -> None:
        """Select the transport path."""
        self._guard(self._link.enable if on else self._link.disable)
        self._serial.block = self._link if on else None

    def legacy_send(self, data: bytes) -> None:
        """Send bytes one at a time through the legacy UART registers."""
        for byte in data:
            self._guard(self._serial.send1, byte)

    def legacy_recv(self, timeout: float) -> bytes:
        """Collect legacy bytes until the window closes."""
        out = bytearray()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            byte = self._guard(self._serial.recv1, False)
            if byte is None:
                time.sleep(LEGACY_POLL_SECONDS)
            else:
                out.append(byte)
        return bytes(out)

    def close(self) -> None:
        """End the session now: mailbox off, UPDI disabled, port closed.

        upditerm ends the UPDI session in a destructor. Left to garbage collection it runs
        while the next session is already mid-frame on the same port and corrupts it.
        """
        serial = self._serial
        serial.__del__()
        updi, serial.updi = serial.updi, None
        if updi is not None:
            updi.__del__()
            updi.ser.dev.close()
            updi.ser = None


def attach(serial: Any) -> UpdiMailbox:
    """Enable the mailbox on an open session, or raise OSError when none is published."""
    serial.recv1(False)  # a core halted by an earlier reset must run before the probe
    serial.attach_block(True)
    if serial.block is None:
        msg = "Gateway firmware publishes no mailbox"
        raise OSError(msg)
    return UpdiMailbox(serial)


def open_mailbox(port: str, baud: int = 115200) -> UpdiMailbox:
    """Open the real UPDI session on ``port`` and attach the mailbox."""
    upditerm = _vendored("upditerm")
    try:
        return attach(upditerm.SerialUPDI(port, baud, block=False))
    except upditerm.TransportError as exc:
        raise TransportFailure("transport", str(exc)) from exc
