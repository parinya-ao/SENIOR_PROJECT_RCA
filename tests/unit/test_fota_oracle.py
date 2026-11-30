"""The oracle passes only a coherent, ordered, current-generation evidence chain."""

from hypothesis import given
from hypothesis import strategies as st

from tools.device_detection.evidence import DeviceRole
from tools.device_detection.firmware_events import (
    CapturedLine,
    FotaEvent,
    StreamKind,
    parse_fota,
)
from tools.fota_oracle import BootOracle, RecoveryOutcome, Status, TransferOracle, recovery_outcome

BUILD = "ab" * 32
NEW = "cd" * 32
SENDER, RECEIVER = DeviceRole.GATEWAY, DeviceRole.TRACKER
CHAIN = [
    ("[GATEWAY] FOTA_START 00000007", SENDER),
    ("[GATEWAY] FOTA_INSTALL_REQUEST", SENDER),
    (f"[RECEIVER] FOTA_BOOT {NEW}", RECEIVER),
    ("[RECEIVER] FOTA_ACTIVE 00000007", RECEIVER),
    (f"[RECEIVER] FOTA_READY {NEW}", RECEIVER),
    ("[GATEWAY] FOTA_SUCCESS 00000007", SENDER),
]


def event(text: str, role: DeviceRole, generation: int = 1) -> FotaEvent:
    """Parse one line captured from ``role`` in ``generation``."""
    parsed = parse_fota(CapturedLine(role, generation, 1, 10, StreamKind.STDOUT, text))
    assert parsed is not None
    return parsed


def feed(oracle: TransferOracle, items: list[tuple[str, DeviceRole]]) -> TransferOracle:
    """Feed lines in order and return the oracle."""
    for text, role in items:
        oracle.observe(event(text, role))
    return oracle


def new_oracle() -> TransferOracle:
    """An oracle for one campaign into build NEW."""
    return TransferOracle(NEW, sender_generation=1, receiver_generation=1)


def test_a_complete_ordered_chain_passes() -> None:
    """Every link observed in a legal order is a pass."""
    oracle = feed(new_oracle(), CHAIN)
    assert oracle.status is Status.PASSED
    assert oracle.session == 7


def test_success_without_a_started_session_does_not_pass() -> None:
    """A stale success alone proves nothing."""
    oracle = feed(new_oracle(), [CHAIN[-1]])
    assert oracle.status is Status.FAILED


def test_success_of_a_different_session_fails() -> None:
    """A success for another session cannot confirm this update."""
    items = [*CHAIN[:-1], ("[GATEWAY] FOTA_SUCCESS 00000006", SENDER)]
    assert feed(new_oracle(), items).status is Status.FAILED


def test_previous_generation_success_is_ignored_and_counted() -> None:
    """Events from an older connection never satisfy the current campaign."""
    oracle = new_oracle()
    oracle.observe(event("[GATEWAY] FOTA_SUCCESS 00000007", SENDER, generation=0))
    assert (oracle.status, oracle.stale_events) == (Status.PENDING, 1)
    assert feed(oracle, CHAIN).status is Status.PASSED


def test_boot_before_the_install_request_fails() -> None:
    """A reset before installation is an unexpected reset."""
    items = [CHAIN[0], CHAIN[2]]
    assert feed(new_oracle(), items).status is Status.FAILED


def test_booting_the_wrong_build_fails() -> None:
    """The receiver must come up on the approved image."""
    items = [*CHAIN[:2], (f"[RECEIVER] FOTA_BOOT {BUILD}", RECEIVER)]
    assert feed(new_oracle(), items).status is Status.FAILED


def test_duplicate_terminal_event_fails() -> None:
    """A second success after the chain is ambiguous evidence."""
    oracle = feed(new_oracle(), [*CHAIN, CHAIN[-1]])
    assert oracle.status is Status.FAILED


def test_second_start_fails() -> None:
    """One campaign has exactly one session."""
    assert feed(new_oracle(), [CHAIN[0], CHAIN[0]]).status is Status.FAILED


def test_firmware_failure_reports_fail_with_the_offending_line() -> None:
    """FOTA_FAILED ends the campaign and names the line."""
    oracle = feed(new_oracle(), [CHAIN[0], ("[GATEWAY] FOTA_FAILED 00000007", SENDER)])
    assert oracle.status is Status.FAILED
    assert oracle.first_invalid == "[GATEWAY] FOTA_FAILED 00000007"
    assert oracle.last_valid == CHAIN[0][0]


def test_swapped_boards_fail() -> None:
    """A gateway line on the receiver port means the boards are swapped."""
    oracle = new_oracle()
    oracle.observe(event("[GATEWAY] FOTA_START 00000007", RECEIVER))
    assert oracle.status is Status.FAILED


def _position_violations(order: tuple[int, ...]) -> bool:
    at = {value: place for place, value in enumerate(order)}
    rules = [(0, 1), (1, 5), (1, 2), (2, 3), (3, 4)]
    return all(at[first] < at[second] for first, second in rules)


@given(st.permutations(range(6)))
def test_only_a_legal_order_of_the_full_chain_passes(order: list[int]) -> None:
    """For every shuffle, PASSED implies the partial order of the chain holds."""
    oracle = feed(new_oracle(), [CHAIN[index] for index in order])
    assert (oracle.status is Status.PASSED) == _position_violations(tuple(order))


@given(st.integers(min_value=0, max_value=5))
def test_a_truncated_chain_never_passes(length: int) -> None:
    """Missing evidence is never a pass."""
    assert feed(new_oracle(), CHAIN[:length]).status is not Status.PASSED


def test_boot_oracle_passes_the_ordered_boot_chain() -> None:
    """Boot, active session and ready for the expected build, in order."""
    oracle = BootOracle(NEW, 7, generation=2)
    for text in (
        f"[RECEIVER] FOTA_BOOT {NEW}",
        "[RECEIVER] FOTA_ACTIVE 00000007",
        f"[RECEIVER] FOTA_READY {NEW}",
    ):
        oracle.observe(event(text, RECEIVER, generation=2))
    assert oracle.status is Status.PASSED


def test_boot_oracle_rejects_a_different_active_session() -> None:
    """The installed session must be the one that was transferred."""
    oracle = BootOracle(NEW, 7, generation=1)
    oracle.observe(event(f"[RECEIVER] FOTA_BOOT {NEW}", RECEIVER))
    oracle.observe(event("[RECEIVER] FOTA_ACTIVE 00000008", RECEIVER))
    assert oracle.status is Status.FAILED


def test_boot_oracle_fails_on_init_failure_and_ignores_stale_generations() -> None:
    """Initialisation failure is terminal; earlier connections are ignored."""
    oracle = BootOracle(NEW, 7, generation=2)
    oracle.observe(event("[RECEIVER] FOTA_INIT_FAILED", RECEIVER, generation=1))
    assert (oracle.status, oracle.stale_events) == (Status.PENDING, 1)
    oracle.observe(event("[RECEIVER] FOTA_INIT_FAILED", RECEIVER, generation=2))
    assert oracle.status is Status.FAILED


IMAGES = {version: bytes([0xA0 + version]) * 32 for version in range(4)}


def test_recovery_outcome_classifies_the_installed_state() -> None:
    """The readback decides what is installed and the boot must agree."""
    assert recovery_outcome(IMAGES[1], IMAGES, 1, 1, 2) is RecoveryOutcome.ACTIVE_FROM
    assert recovery_outcome(IMAGES[2], IMAGES, 2, 1, 2) is RecoveryOutcome.ACTIVE_TO
    assert recovery_outcome(IMAGES[0], IMAGES, 0, 1, 2) is RecoveryOutcome.GOLDEN
    assert recovery_outcome(IMAGES[1], IMAGES, None, 1, 2) is RecoveryOutcome.HOLD_FOR_UPDI


def test_recovery_outcome_is_unsafe_for_partial_or_disagreeing_state() -> None:
    """A half-written image, or a boot that disagrees with the flash, is unsafe."""
    partial = IMAGES[2][:16] + IMAGES[1][16:]
    assert recovery_outcome(partial, IMAGES, 2, 1, 2) is RecoveryOutcome.UNSAFE
    assert recovery_outcome(IMAGES[2], IMAGES, 1, 1, 2) is RecoveryOutcome.UNSAFE
    assert recovery_outcome(IMAGES[0], IMAGES, 0, 2, 3) is RecoveryOutcome.GOLDEN


def test_boot_oracle_without_a_known_session_accepts_any_active_session() -> None:
    """After a recovery or an earlier install the journal session is not known to the host."""
    oracle = BootOracle(NEW, None, generation=1)
    for text in (
        f"[RECEIVER] FOTA_BOOT {NEW}",
        "[RECEIVER] FOTA_ACTIVE 00000042",
        f"[RECEIVER] FOTA_READY {NEW}",
    ):
        oracle.observe(event(text, RECEIVER))
    assert oracle.status is Status.PASSED
