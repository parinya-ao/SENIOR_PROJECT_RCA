"""Error types that cross capability boundaries."""


class ContractError(ValueError):
    """The canonical contract or a value derived from it is invalid."""


class FirmwareError(ValueError):
    """A firmware image or artifact violates the target contract."""


class SafetyError(RuntimeError):
    """A hardware operation was refused or could not be proven safe."""
