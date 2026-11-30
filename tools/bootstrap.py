"""Composition root: the only place that resolves paths and wires concrete adapters."""

from pathlib import Path

from tools.contract.loader import load_contract
from tools.contract.schema import Contract

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def contract(root: Path = PROJECT_ROOT) -> Contract:
    """Load the canonical contract from ``root``; tests inject another root."""
    return load_contract(root)
