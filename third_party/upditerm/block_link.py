"""Block transport to the Gateway's SRAM mailbox over UPDI (local addition to upditerm).

The firmware mailbox layout lives in src/sender/updi_block.h. Stores use UPDI REPEAT with
pointer auto-increment and RSD (no per-byte ACK); every stored block is read back byte for byte
before the MCU is told to consume it.
"""

import time

MAGIC = 0xB1
GPIOR0, GPIOR1 = 0x1C, 0x1D  # the firmware publishes the mailbox address here
SRAM = range(0x4000, 0x8000)
OFF_MAGIC, OFF_MODE, OFF_RX_FULL, OFF_TX_FULL, OFF_TX_LEN = 0, 1, 2, 3, 4
OFF_RX_LEN, OFF_RX, OFF_TX = 5, 6, 261
RX_BYTES, TX_BYTES = 255, 128

SYNCH, ACK = 0x55, 0x40
STCS, CTRLA_REG, RSD = 0xC0, 0x02, 0x08
ST_PTR16, ST_INC, LD_INC, REPEAT = 0x69, 0x64, 0x24, 0xA0
REPEAT_MAX = 256
RETRIES = 3
WAIT_SECONDS = 5.0
POLL_SECONDS = 0.001


class BlockError(RuntimeError):
    """The mailbox protocol failed; the connection can no longer be trusted."""


def _pointer(address):
    return [SYNCH, ST_PTR16, address & 0xFF, address >> 8]


def st_block(updi, address, data):
    """Store ``data`` at ``address`` in one write; ACKs are off only while the data streams."""
    frame = [SYNCH, STCS | CTRLA_REG, RSD, *_pointer(address)]
    for start in range(0, len(data), REPEAT_MAX):
        part = data[start : start + REPEAT_MAX]
        frame += [SYNCH, REPEAT, len(part) - 1, SYNCH, ST_INC, *part]
    frame += [SYNCH, STCS | CTRLA_REG, 0]
    updi.send(frame)


def ld_block(updi, address, length):
    """Load ``length`` bytes from ``address`` using REPEAT and pointer auto-increment."""
    updi.send(_pointer(address))
    updi.recv(1, bytes([ACK]))
    out = b""
    for start in range(0, length, REPEAT_MAX):
        count = min(REPEAT_MAX, length - start)
        updi.send([SYNCH, REPEAT, count - 1, SYNCH, LD_INC])
        out += updi.recv(count)
    return out


class BlockLink:
    """One host connection to the firmware mailbox."""

    def __init__(self, updi, base):
        self.updi = updi
        self.base = base

    @classmethod
    def probe(cls, updi):
        """Return a link when the firmware publishes a valid mailbox, else None."""
        base = updi.lds(GPIOR0) | updi.lds(GPIOR1) << 8
        if base not in SRAM or base + OFF_TX + TX_BYTES > SRAM.stop:
            return None
        return cls(updi, base) if updi.lds(base + OFF_MAGIC) == MAGIC else None

    def enable(self):
        """Tell the firmware to use the mailbox for this session."""
        self.updi.sts8(self.base + OFF_MODE, 1)

    def disable(self):
        """Return the firmware to the single-byte UART path."""
        self.updi.sts8(self.base + OFF_MODE, 0)

    def _state(self):
        mode, rx_full, tx_full, tx_len = ld_block(self.updi, self.base + OFF_MODE, 4)
        if mode != 1:
            msg = "target left block mode (reset or other host)"
            raise BlockError(msg)
        return rx_full, tx_full, tx_len

    def put(self, data, timeout=WAIT_SECONDS):
        """Deliver ``data`` to the MCU; each mailbox-sized part is verified before it is released."""
        for start in range(0, len(data), RX_BYTES):
            part = bytes(data[start : start + RX_BYTES])
            deadline = time.monotonic() + timeout
            while self._state()[0]:
                if time.monotonic() > deadline:
                    msg = "firmware did not consume the previous block"
                    raise BlockError(msg)
                time.sleep(POLL_SECONDS)
            self._store(bytes([len(part)]) + part)
            self.updi.sts8(self.base + OFF_RX_FULL, 1)

    def _store(self, payload):
        for _ in range(RETRIES):
            st_block(self.updi, self.base + OFF_RX_LEN, payload)
            if ld_block(self.updi, self.base + OFF_RX_LEN, len(payload)) == payload:
                return
        msg = "block readback differs from the stored bytes"
        raise BlockError(msg)

    def get(self):
        """Collect the pending MCU line, or b'' when there is none."""
        _, tx_full, tx_len = self._state()
        if not tx_full:
            return b""
        if not 0 < tx_len <= TX_BYTES:
            msg = f"invalid MCU output length {tx_len}"
            raise BlockError(msg)
        data = ld_block(self.updi, self.base + OFF_TX, tx_len)
        self.updi.sts8(self.base + OFF_TX_FULL, 0)
        return data
