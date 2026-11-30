"""Build Intel HEX text for tests; an independent encoder, not the code under test."""

from collections.abc import Mapping

MAX_RECORD = 16


def record(offset: int, kind: int, data: bytes) -> str:
    """Return one checksummed Intel HEX record line."""
    body = bytes([len(data), offset >> 8 & 0xFF, offset & 0xFF, kind]) + data
    return ":" + (body + bytes([(-sum(body)) & 0xFF])).hex().upper()


def eof() -> str:
    """Return the end-of-file record."""
    return record(0, 1, b"")


def image(memory: Mapping[int, int], *, segment: bool = False) -> str:
    """Encode sparse bytes with extended linear (or segment) address records."""
    lines: list[str] = []
    upper = None
    run: list[int] = []

    def flush() -> None:
        for index in range(0, len(run), MAX_RECORD):
            chunk = run[index : index + MAX_RECORD]
            address = chunk[0]
            lines.append(record(address & 0xFFFF, 0, bytes(memory[a] for a in chunk)))
        run.clear()

    for address in sorted(memory):
        high = address >> 16
        if high != upper or (run and address != run[-1] + 1) or (run and address & 0xFFFF == 0):
            flush()
        if high != upper:
            upper = high
            if segment:
                lines.append(record(0, 2, ((high << 12) & 0xFFFF).to_bytes(2, "big")))
            else:
                lines.append(record(0, 4, high.to_bytes(2, "big")))
        run.append(address)
    flush()
    lines.append(eof())
    return "\n".join(lines) + "\n"
