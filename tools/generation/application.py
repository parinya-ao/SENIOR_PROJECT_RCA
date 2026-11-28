"""Select the Receiver application behavior; version and behavior are independent inputs."""

from tools.core.errors import ContractError

MAX_VERSION = 0xFFFFFFFF
GOLDEN = "golden"
SLOW = "a"
FAST = "b"
BEHAVIORS = (SLOW, FAST)


def behavior_for(version: int) -> str:
    """Return the campaign behavior of a normal version: A on odd, B on even."""
    return BEHAVIORS[(version - 1) % 2]


def led_interval_ms(slow_ms: int, fast_ms: int, version: int, behavior: str) -> int:
    """Return the LED half-period; the Golden image (version 0) never blinks."""
    if not 0 <= version <= MAX_VERSION:
        msg = f"firmware version out of range: {version}"
        raise ContractError(msg)
    if version == 0:
        if behavior != GOLDEN:
            msg = "version 0 is the Golden image and has no A/B behavior"
            raise ContractError(msg)
        return 0
    if behavior not in BEHAVIORS:
        msg = f"behavior must be one of {BEHAVIORS}, got {behavior!r}"
        raise ContractError(msg)
    return slow_ms if behavior == SLOW else fast_ms
