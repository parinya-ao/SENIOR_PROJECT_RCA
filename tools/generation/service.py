"""Render, write and drift-check every generated artifact from one contract load."""

from pathlib import Path

from tools.contract.loader import load_contract
from tools.core.errors import ContractError
from tools.generation import board, protocol

GENERATED = "generated"
# Build products owned by the firmware pipeline, not by the generator.
BUILD_PRODUCTS = frozenset({"firmware_image.h", "firmware_image.bin"})


def render_all(root: Path) -> dict[Path, str]:
    """Return every generated file's exact content, keyed by absolute path."""
    contract = load_contract(root)
    try:
        config = protocol.load(root / "config/config.toml")
    except ValueError as error:
        raise ContractError(str(error)) from error
    out = root / GENERATED
    return {
        out / "fota_memory_layout.h": protocol.render_memory(config),
        out / "protocol_constants.h": protocol.render(config),
        out / "board_config.h": board.render_board(contract),
        out / "platformio.ini": board.render_ini(contract),
    }


def drift(root: Path) -> list[str]:
    """Describe every missing, stale or unexpected generated file; empty means in sync."""
    expected = render_all(root)
    problems = [
        f"{'missing' if not path.exists() else 'stale'}: {path.relative_to(root)}"
        for path, content in expected.items()
        if not path.exists() or path.read_text() != content
    ]
    out = root / GENERATED
    if out.exists():
        problems += [
            f"unexpected: {path.relative_to(root)}"
            for path in sorted(out.rglob("*"))
            if path.is_file()
            and path not in expected
            and path.relative_to(out).as_posix() not in BUILD_PRODUCTS
        ]
    return problems


def write(root: Path) -> list[Path]:
    """Write every generated file whose content changed; return the changed paths."""
    changed = []
    for path, content in render_all(root).items():
        if not path.exists() or path.read_text() != content:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)
            changed.append(path)
    return changed
