"""The Receiver's SD card as a seekable byte stream, served by the MCU's own SD driver.

The firmware (lab/sd_lab/src/sd_link.h) reads and writes whole sectors on request and keeps one
512-byte SRAM buffer; this adapter moves the bytes through that buffer over UPDI and checks every
sector with CRC-32. No PC-side card reader is involved.
"""

import time
import zlib
from typing import Protocol

from tools.adapters.updi_mailbox import TransportFailure, open_mailbox

SECTOR = 512
REPLY_SECONDS = 10.0
POLL_SECONDS = 0.002
ERROR_PREFIX = b"SD ERROR "
READY_PREFIX = b"SD READY "
READY_SECONDS = 40.0
RETRY_SECONDS = 0.5


class SdLinkError(OSError):
    """The on-board SD service refused or failed a request."""


class SdPort(Protocol):
    """The slice of the mailbox adapter the SD service needs."""

    def put(self, data: bytes, timeout: float = ...) -> None:
        """Send one frame to the firmware."""

    def get(self) -> bytes:
        """Return the pending firmware line, or b''."""

    def read_memory(self, address: int, length: int) -> bytes:
        """Read SRAM at an absolute address."""

    def write_memory(self, address: int, data: bytes) -> None:
        """Write SRAM at an absolute address."""


class RemoteSd:
    """Read/write access to the SD card, one sector at a time, through the firmware."""

    def __init__(self, port: SdPort) -> None:
        """Drain boot lines, then ask the firmware for the card capacity and buffer address."""
        self._port = port
        self._position = 0
        self._cached: tuple[int, bytes] | None = None
        boot = self._drain()
        fields = self._ask("@S", READY_PREFIX).split()
        self.sectors = int(fields[0], 16)
        self._buffer = int(fields[1], 16)
        if self.sectors == 0:
            reason = boot[-1].decode(errors="replace").strip() if boot else "no boot report"
            msg = f"SD card not initialised by the firmware ({reason})"
            raise SdLinkError(msg)

    def _drain(self) -> list[bytes]:
        lines = []
        while line := self._port.get():
            lines.append(line)
        return lines

    def _ask(self, frame: str, prefix: bytes) -> str:
        """Send one frame and return the reply fields after ``prefix``; errors raise."""
        self._port.put(frame.encode() + b"\n")
        deadline = time.monotonic() + REPLY_SECONDS
        while time.monotonic() < deadline:
            line = self._port.get()
            if line.startswith(ERROR_PREFIX):
                reason = line[len(ERROR_PREFIX) :].decode().strip()
                msg = f"SD service refused {frame.split(maxsplit=1)[0]}: {reason}"
                raise SdLinkError(msg)
            if line.startswith(prefix):
                return line[len(prefix) :].decode().strip()
            if line.startswith(READY_PREFIX):  # a boot announcement that arrived late
                continue
            if line:
                msg = f"unexpected SD service line {line!r}"
                raise SdLinkError(msg)
            time.sleep(POLL_SECONDS)
        msg = f"SD service did not answer {frame.split(maxsplit=1)[0]} within {REPLY_SECONDS:.0f}s"
        raise SdLinkError(msg)

    def _sector(self, lba: int) -> bytes:
        if self._cached is not None and self._cached[0] == lba:
            return self._cached[1]
        fields = self._ask(f"@R {lba:08X}", b"SD R ").split()
        data = self._port.read_memory(self._buffer, SECTOR)
        if int(fields[0], 16) != lba or int(fields[1], 16) != zlib.crc32(data):
            msg = f"SD sector {lba} failed the CRC check between the card and the host"
            raise SdLinkError(msg)
        self._cached = (lba, data)
        return data

    def _store(self, lba: int, data: bytes) -> None:
        crc = zlib.crc32(data)
        self._port.write_memory(self._buffer, data)
        fields = self._ask(f"@W {lba:08X} {crc:08X}", b"SD W ").split()
        if int(fields[0], 16) != lba or int(fields[1], 16) != crc:
            msg = f"SD sector {lba} write acknowledgement does not match"
            raise SdLinkError(msg)
        self._cached = None

    def seek(self, offset: int, whence: int = 0) -> int:
        """Move the byte position (absolute only)."""
        if whence != 0 or offset < 0:
            msg = "SD stream supports absolute seeks only"
            raise SdLinkError(msg)
        self._position = offset
        return offset

    def tell(self) -> int:
        """Return the byte position."""
        return self._position

    def read(self, size: int) -> bytes:
        """Return up to ``size`` bytes from the position, short only at the end of the card."""
        end = min(self._position + size, self.sectors * SECTOR)
        out = bytearray()
        while self._position < end:
            lba, skip = divmod(self._position, SECTOR)
            chunk = self._sector(lba)[skip : skip + end - self._position]
            out += chunk
            self._position += len(chunk)
        return bytes(out)

    def write(self, data: bytes) -> int:
        """Write ``data`` at the position inside a window armed for exactly its sectors."""
        end = self._position + len(data)
        if end > self.sectors * SECTOR:
            msg = "SD write extends beyond the card"
            raise SdLinkError(msg)
        if not data:
            return 0
        first, last = self._position // SECTOR, (end - 1) // SECTOR
        self._ask(f"@A {first:08X} {last - first + 1:08X}", b"SD ARMED ")
        written = 0
        for lba in range(first, last + 1):
            start = max(self._position, lba * SECTOR)
            stop = min(end, (lba + 1) * SECTOR)
            if stop - start == SECTOR:
                sector = data[written : written + SECTOR]
            else:
                current = bytearray(self._sector(lba))
                current[start - lba * SECTOR : stop - lba * SECTOR] = data[
                    written : written + stop - start
                ]
                sector = bytes(current)
            self._store(lba, sector)
            written += stop - start
            self._position = stop
        return written

    def flush(self) -> None:
        """Writes are verified by readback in the firmware before they are acknowledged."""

    def sync(self) -> None:
        """Nothing is buffered on the host."""

    def close(self) -> None:
        """Release the mailbox session."""
        close = getattr(self._port, "close", None)
        if close is not None:
            close()

    def __enter__(self) -> RemoteSd:
        """Use as a context manager."""
        return self

    def __exit__(self, *_: object) -> None:
        """Release the session."""
        self.close()


def open_card(port: str, wait: float = READY_SECONDS) -> RemoteSd:
    """Attach to the Receiver's SD service, waiting for the firmware to power and init the card."""
    deadline = time.monotonic() + wait
    while True:
        link = None
        try:
            link = open_mailbox(port)
            return RemoteSd(link)
        except OSError, TransportFailure:
            if link is not None:
                link.close()
            if time.monotonic() >= deadline:
                raise
            time.sleep(RETRY_SECONDS)
