"""Block transport over UPDI: exact framing, exact readback, resync after a target reset."""

import importlib.util
import sys
from typing import Any
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

DIR = Path(__file__).resolve().parents[2] / "third_party/upditerm"
BASE = 0x5000
SYNCH, ACK = 0x55, 0x40
ASI_OCD_CTRLA, ASI_OCD_STATUS, ASI_RESET_REQ = 0x4, 0x5, 0x8
OCD_RUN, RESET_VALUE = 0x02, 0x59


def _load(name: str) -> ModuleType:
    sys.path.insert(0, str(DIR))
    try:
        spec = importlib.util.spec_from_file_location(name, DIR / f"{name}.py")
        assert spec is not None
        assert spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(str(DIR))
    return module


upditerm = _load("upditerm")
block_link = _load("block_link")


class Target:
    """A UPDI target model: data space, pointer, REPEAT, RSD and the firmware mailbox side."""

    def __init__(self) -> None:
        """Start with the published mailbox and empty buffers."""
        self.mem = bytearray(0x10000)
        self.mem[0x1C], self.mem[0x1D] = BASE & 0xFF, BASE >> 8  # GPIOR0/1 publish the mailbox
        self.mem[BASE] = block_link.MAGIC
        self.pointer = 0
        self.repeat = 0
        self.ctrla = 0
        self.stream = bytearray()
        self.store_to: int | None = None
        self.out = bytearray()
        self.frames: list[bytes] = []
        self.received: list[bytes] = []
        self.halted = False  # OCD stop-on-reset: the core waits for ASI_OCD_CTRLA RUN
        self.resets = 0
        self.restart_ok = True  # False models firmware that never boots again
        self.rehalt = False  # True models a core that halts again after being resumed

    def feed(self, data: bytes) -> None:
        """Feed host bytes to the model."""
        self.frames.append(bytes(data))
        self.stream += data
        while self._step():
            pass

    def _ack(self) -> None:
        if not self.ctrla & block_link.RSD:
            self.out.append(ACK)

    def _step(self) -> bool:  # noqa: C901, PLR0911, PLR0912, PLR0915
        s = self.stream
        if self.store_to is not None:  # the data byte of an STS has no SYNCH
            if not s:
                return False
            self.mem[self.store_to] = s[0]
            self.store_to = None
            self.out.append(ACK)
            del s[:1]
            self.firmware()
            return True
        if len(s) < 2 or s[0] != SYNCH:
            return False
        op = s[1]
        if op & 0xE0 == 0xC0:  # STCS
            if len(s) < 3:
                return False
            if op & 0x0F == block_link.CTRLA_REG:
                self.ctrla = s[2]
            elif op & 0x0F == ASI_RESET_REQ and s[2] == RESET_VALUE:
                self._reset()
            elif op & 0x0F == ASI_OCD_CTRLA and s[2] == OCD_RUN:
                self._resume()
            del s[:3]
        elif op == 0x69:  # ST ptr, 16-bit address
            if len(s) < 4:
                return False
            self.pointer = s[2] | s[3] << 8
            self._ack()
            del s[:4]
        elif op == 0xA0:  # REPEAT
            if len(s) < 3:
                return False
            self.repeat = s[2] + 1
            del s[:3]
        elif op == 0x64:  # ST *ptr++, 8-bit data, repeated
            if len(s) < 2 + self.repeat:
                return False
            for index in range(self.repeat):
                self.mem[self.pointer] = s[2 + index]
                self.pointer += 1
                self._ack()
            del s[: 2 + self.repeat]
            self.repeat = 0
        elif op == 0x24:  # LD *ptr++, 8-bit data, repeated
            for _ in range(self.repeat):
                self.out.append(self.mem[self.pointer])
                self.pointer += 1
            del s[:2]
            self.repeat = 0
        elif op & 0xE0 == 0x80:  # LDCS: only ASI_OCD_STATUS carries state (bit 0: stopped)
            self.out.append(int(self.halted) if op & 0x0F == ASI_OCD_STATUS else 0)
            del s[:2]
            return True
        elif op == 0x04:  # LDS, 16-bit address
            if len(s) < 4:
                return False
            self.out.append(self.mem[s[2] | s[3] << 8])
            del s[:4]
        elif op == 0x44:  # STS, 16-bit address; the data byte follows after an ACK
            if len(s) < 4:
                return False
            self.store_to = s[2] | s[3] << 8
            self.out.append(ACK)
            del s[:4]
            return True
        else:
            msg = f"unmodelled UPDI instruction {op:#x}"
            raise AssertionError(msg)
        self.firmware()
        return True

    def _reset(self) -> None:
        """A reset clears the mailbox and halts the core because OCD stop-on-reset is on."""
        self.resets += 1
        self.halted = True
        self.mem[BASE : BASE + 400] = bytes(400)
        self.mem[0x1C] = self.mem[0x1D] = 0

    def _resume(self) -> None:
        """OCD RUN lets the firmware boot and publish its mailbox again."""
        self.halted = self.rehalt
        if self.restart_ok:
            self.mem[0x1C], self.mem[0x1D] = BASE & 0xFF, BASE >> 8
            self.mem[BASE] = block_link.MAGIC

    def firmware(self) -> None:
        """What the Gateway does between host operations."""
        box = BASE
        if self.mem[box + block_link.OFF_RX_FULL]:
            length = self.mem[box + block_link.OFF_RX_LEN]
            start = box + block_link.OFF_RX
            self.received.append(bytes(self.mem[start : start + length]))
            self.mem[box + block_link.OFF_RX_FULL] = 0

    def say(self, line: bytes) -> None:
        """Run the firmware step."""
        box = BASE
        self.mem[box + block_link.OFF_TX : box + block_link.OFF_TX + len(line)] = line
        self.mem[box + block_link.OFF_TX_LEN] = len(line)
        self.mem[box + block_link.OFF_TX_FULL] = 1


class FakeSerial:
    """Half-duplex port: every transmitted byte is echoed; responses come from the target."""

    def __init__(self, target: Target) -> None:
        """Attach the model."""
        self.target = target
        self.inbox = bytearray()
        self.dev = SimpleNamespace(baudrate=115200)

    def send(self, data: bytes) -> None:
        """Echo and answer."""
        self.target.out.clear()
        self.target.feed(data)
        self.inbox += self.target.out

    def recv(self, length: int, expected: bytes | None = None) -> bytes:
        """Return the pending response bytes."""
        data = bytes(self.inbox[:length])
        del self.inbox[:length]
        assert len(data) == length, "short read"
        assert expected is None or data == expected
        return data


def _link(target: Target) -> Any:
    updi = object.__new__(upditerm.UPDI)
    updi.ser = FakeSerial(target)
    return updi


def test_probe_finds_the_mailbox_through_the_published_address() -> None:
    """GPIOR0/1 give the address and the magic byte proves it."""
    link = block_link.BlockLink.probe(_link(Target()))
    assert link is not None
    assert link.base == BASE


def test_probe_rejects_firmware_without_a_mailbox() -> None:
    """A stale or missing address is not trusted."""
    target = Target()
    target.mem[BASE] = 0
    assert block_link.BlockLink.probe(_link(target)) is None
    target.mem[0x1C], target.mem[0x1D] = 0, 0
    assert block_link.BlockLink.probe(_link(target)) is None


def test_put_delivers_the_exact_bytes_in_one_handoff() -> None:
    """Length, payload and flag reach the mailbox; the MCU consumes exactly the payload."""
    target = Target()
    link = block_link.BlockLink.probe(_link(target))
    link.enable()
    payload = bytes(range(block_link.RX_BYTES))
    link.put(payload)
    assert target.received == [payload]
    assert not target.ctrla & block_link.RSD, "acknowledgements are switched back on"


def test_block_transfers_longer_than_one_repeat_are_segmented() -> None:
    """REPEAT counts one byte, so longer transfers continue on the auto-incremented pointer."""
    target = Target()
    updi = _link(target)
    data = bytes(i * 7 % 256 for i in range(700))
    block_link.st_block(updi, 0x6000, data)
    assert bytes(target.mem[0x6000 : 0x6000 + 700]) == data
    assert block_link.ld_block(updi, 0x6000, 700) == data


def test_put_splits_a_payload_larger_than_the_mailbox() -> None:
    """Each mailbox-sized part is its own acknowledged handoff."""
    target = Target()
    link = block_link.BlockLink.probe(_link(target))
    link.enable()
    payload = bytes(i % 251 for i in range(block_link.RX_BYTES + 50))
    link.put(payload)
    assert b"".join(target.received) == payload
    assert [len(part) for part in target.received] == [block_link.RX_BYTES, 50]


def test_put_detects_a_corrupted_store_and_retries_then_fails() -> None:
    """A byte that differs on readback is never published to the MCU."""
    target = Target()
    link = block_link.BlockLink.probe(_link(target))
    link.enable()
    original = target.firmware

    def corrupt() -> None:
        target.mem[BASE + block_link.OFF_RX + 3] = 0xEE
        original()

    target.firmware = corrupt  # type: ignore[method-assign]
    with pytest.raises(block_link.BlockError, match="readback"):
        link.put(b"0123456789")
    assert target.received == []


def test_put_fails_when_the_target_left_block_mode() -> None:
    """A reset clears the mode byte; the host must not keep writing blindly."""
    target = Target()
    link = block_link.BlockLink.probe(_link(target))
    link.enable()
    target.mem[BASE + block_link.OFF_MODE] = 0
    with pytest.raises(block_link.BlockError, match="block mode"):
        link.put(b"x")


def test_get_collects_a_line_and_releases_the_mailbox() -> None:
    """The host reads the exact bytes and clears the flag so the MCU may reuse it."""
    target = Target()
    link = block_link.BlockLink.probe(_link(target))
    link.enable()
    assert link.get() == b""
    target.say(b"[GATEWAY] UART1 0000000A READY\n")
    assert link.get() == b"[GATEWAY] UART1 0000000A READY\n"
    assert target.mem[BASE + block_link.OFF_TX_FULL] == 0
    assert link.get() == b""


def test_get_rejects_an_impossible_length() -> None:
    """A length outside the mailbox is a protocol failure, not data."""
    target = Target()
    link = block_link.BlockLink.probe(_link(target))
    link.enable()
    target.mem[BASE + block_link.OFF_TX_LEN] = 200
    target.mem[BASE + block_link.OFF_TX_FULL] = 1
    with pytest.raises(block_link.BlockError, match="length"):
        link.get()


def _serial_updi(target: Target) -> Any:
    port = object.__new__(upditerm.SerialUPDI)
    port.updi = _link(target)
    port.block = None
    return port


def test_session_start_clears_block_mode_left_on_by_a_crashed_host() -> None:
    """A plain session must not inherit a mailbox mode nobody is serving."""
    target = Target()
    target.mem[BASE + block_link.OFF_MODE] = 1
    port = _serial_updi(target)
    port.attach_block(wanted=False)
    assert port.block is None
    assert target.mem[BASE + block_link.OFF_MODE] == 0


def test_block_session_enables_the_mailbox() -> None:
    """-b turns the mailbox on when the firmware publishes one."""
    target = Target()
    port = _serial_updi(target)
    port.attach_block(wanted=True)
    assert port.block is not None
    assert target.mem[BASE + block_link.OFF_MODE] == 1


def test_block_session_falls_back_when_the_firmware_has_no_mailbox() -> None:
    """Old firmware keeps the single-byte path."""
    target = Target()
    target.mem[0x1C], target.mem[0x1D] = 0, 0
    port = _serial_updi(target)
    port.attach_block(wanted=True)
    assert port.block is None


class Pipe:
    """Console that yields scripted bytes then end-of-input, collecting what is printed."""

    def __init__(self, data: bytes) -> None:
        """Script the console input."""
        self.data = list(data)
        self.out = bytearray()

    def get(self) -> int | None:
        """Return the next scripted byte."""
        return self.data.pop(0) if self.data else None

    def put(self, byte: int) -> None:
        """Collect printed bytes."""
        self.out.append(byte)


def test_terminal_sends_each_input_line_as_one_block_and_prints_mcu_lines() -> None:
    """The writer batches a line into one handoff; the reader prints the MCU's lines."""
    target = Target()
    port = _serial_updi(target)
    port.attach_block(wanted=True)
    port.updi.ser.target = target
    target.say(b"[GATEWAY] UART1 0000000A READY\n")
    console = Pipe(b"@H 0000000A\n@S 1\n")
    terminal = upditerm.Terminal(console, port)
    terminal.wait()
    assert target.received == [b"@H 0000000A\n", b"@S 1\n"]
    assert bytes(console.out).startswith(b"[GATEWAY] UART1 0000000A READY\n")
