"""The one strict Intel HEX parser; it rejects anything ambiguous or malformed."""

from tools.core.errors import FirmwareError

_RECORD_DATA = 0
_RECORD_EOF = 1
_RECORD_SEGMENT_ADDRESS = 2
_RECORD_LINEAR_ADDRESS = 4
_RECORD_START_ADDRESS_TYPES = (3, 5)
_MIN_RECORD_LENGTH = 5
_ADDRESS_RECORD_LENGTH = 2


def _fail(message: str, line_number: int) -> FirmwareError:
    return FirmwareError(f"{message} at line {line_number}")


def _record(line: str, line_number: int) -> bytes:
    try:
        record = bytes.fromhex(line[1:])
    except ValueError as exc:
        raise _fail("invalid Intel HEX bytes", line_number) from exc
    if (
        len(record) < _MIN_RECORD_LENGTH
        or record[0] != len(record) - _MIN_RECORD_LENGTH
        or sum(record) & 0xFF
    ):
        raise _fail("invalid Intel HEX length/checksum", line_number)
    return record


class _State:
    """Mutable parse state for one file."""

    def __init__(self) -> None:
        self.memory: dict[int, int] = {}
        self.upper = 0
        self.eof = False


def _apply(state: _State, record: bytes, line_number: int) -> None:
    length, offset, kind = record[0], int.from_bytes(record[1:3], "big"), record[3]
    data = record[4 : 4 + length]
    if kind == _RECORD_DATA:
        for index, byte in enumerate(data):
            address = state.upper + offset + index
            if state.memory.get(address, byte) != byte:
                msg = f"conflicting Intel HEX data at address 0x{address:X}"
                raise FirmwareError(msg)
            state.memory[address] = byte
    elif kind == _RECORD_EOF:
        if length != 0 or offset != 0:
            raise _fail("invalid Intel HEX EOF", line_number)
        state.eof = True
    elif kind in (_RECORD_SEGMENT_ADDRESS, _RECORD_LINEAR_ADDRESS):
        if length != _ADDRESS_RECORD_LENGTH:
            raise _fail("invalid Intel HEX address record", line_number)
        shift = 4 if kind == _RECORD_SEGMENT_ADDRESS else 16
        state.upper = int.from_bytes(data, "big") << shift
    elif kind not in _RECORD_START_ADDRESS_TYPES:
        msg = f"unsupported Intel HEX record type {kind}"
        raise FirmwareError(msg)


def parse_intel_hex(text: str) -> dict[int, int]:
    """Return validated bytes keyed by absolute address.

    The map holds only bytes present in the file, so a stray high address cannot
    allocate a gap; callers must bound the keys before expanding a region.
    """
    state = _State()
    for line_number, line in enumerate(text.splitlines(), 1):
        if not line:
            continue
        if state.eof or not line.startswith(":"):
            raise _fail("invalid Intel HEX record", line_number)
        _apply(state, _record(line, line_number), line_number)
    if not state.eof:
        msg = "Intel HEX EOF record is missing"
        raise FirmwareError(msg)
    return state.memory
