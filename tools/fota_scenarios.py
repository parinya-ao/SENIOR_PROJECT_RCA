"""Scenario catalog: what each HIL scenario needs, does, and where else it is covered."""

from dataclasses import dataclass
from enum import StrEnum

HARDWARE_SUITES = ("smoke", "e2e", "rf", "recovery", "security")
SUITE_BY_PREFIX = {
    "SMOKE": "smoke",
    "E2E": "e2e",
    "RF": "rf",
    "REC": "recovery",
    "SEC": "security",
}
SELECT_ALL = "all"
INFRA_SUITE = "infra"


class Capability(StrEnum):
    """Bench facilities a scenario may require."""

    UPDI_ACCESS = "updi_access"
    UPDI_RESET = "updi_reset"
    RF_BENCH = "rf_bench"
    PROVISIONED_RECEIVER = "provisioned_receiver"
    SD_GOLDEN = "sd_golden"
    POWER_CONTROL = "power_control"
    FAULT_INJECTION = "fault_injection"
    ALT_AUTH_KEYS = "alt_auth_keys"


@dataclass(frozen=True)
class Scenario:
    """One verifiable behavior with its requirements and how it is executed or covered."""

    id: str
    case: str
    suite: str
    requires: frozenset[Capability] = frozenset()
    operations: tuple[str, ...] = ()
    executor: str | None = None
    host_coverage: str | None = None
    mandatory: bool = True


UPDI = frozenset({Capability.UPDI_ACCESS})
RESET = UPDI | {Capability.UPDI_RESET}
CAMPAIGN = RESET | {
    Capability.RF_BENCH,
    Capability.PROVISIONED_RECEIVER,
    Capability.SD_GOLDEN,
}
FAULTS = CAMPAIGN | {Capability.FAULT_INJECTION}
FORGED = CAMPAIGN | {Capability.ALT_AUTH_KEYS}
HOST_RF = "tests/fota fault sweep and retry exhaustion"
HOST_AUTH = "tests/fota authentication rejection"
READ = ("read-only UPDI snapshot",)
RESETS = ("authorized UPDI reset", "serial capture")
RF = ("authorized 915 MHz FOTA transfer", "serial capture")


Row = tuple[str, frozenset[Capability], tuple[str, ...], str | None, str | None]


def _suite(prefix: str, rows: list[Row]) -> list[Scenario]:
    return [
        Scenario(
            f"{prefix}-{number:02d}",
            case,
            SUITE_BY_PREFIX[prefix],
            requires,
            operations,
            executor,
            coverage,
        )
        for number, (case, requires, operations, executor, coverage) in enumerate(rows, 1)
    ]


def _infra(names: list[str]) -> list[Scenario]:
    return [
        Scenario(f"INFRA-{number:02d}", name, INFRA_SUITE, host_coverage=name)
        for number, name in enumerate(names, 1)
    ]


_SMOKE: list[Row] = [
    ("identity_gateway", UPDI, READ, "smoke", None),
    ("identity_receiver", UPDI, READ, "smoke", None),
    ("receiver_fuses", UPDI, READ, "smoke", None),
    ("flash_layout", UPDI, READ, "smoke", None),
    ("artifact_digests", frozenset(), ("host-side artifact hashing",), "smoke", None),
    ("sender_ready", RESET, ("gateway status command",), "smoke", None),
    ("receiver_boot", RESET, RESETS, "smoke", None),
    ("golden_authenticates", RESET, ("receiver golden check",), "smoke", None),
    ("power_cycle", RESET | {Capability.POWER_CONTROL}, (), None, "no relay fixture on this bench"),
    ("clean_shutdown", UPDI, ("port ownership check",), "smoke", None),
]
_E2E: list[Row] = [
    ("happy_path", CAMPAIGN, RF, "campaign", None),
    ("three_consecutive", CAMPAIGN, RF, "campaign", None),
    ("multi_page_image", CAMPAIGN, RF, "geometry", None),
    ("partial_last_fragment", CAMPAIGN, RF, "geometry", None),
    ("partial_last_page", CAMPAIGN, RF, "geometry", None),
    ("persistence_after_reboot", CAMPAIGN, RF, "campaign", None),
    ("e2e_duplicate_data", FAULTS, RF, None, HOST_RF),
    ("duplicate_install", CAMPAIGN, RF, "rollback", None),
    ("external_image", CAMPAIGN, RF, "campaign", None),
    ("application_readback", CAMPAIGN, RF, "geometry", None),
]
_RF: list[Row] = [
    ("rf_lost_start", FAULTS, RF, None, HOST_RF),
    ("rf_lost_data", FAULTS, RF, None, HOST_RF),
    ("rf_lost_ack", FAULTS, RF, None, HOST_RF),
    ("rf_corrupt_data", FAULTS, RF, None, HOST_RF),
    ("rf_duplicate_data", FAULTS, RF, None, HOST_RF),
    ("rf_reordered_data", FAULTS, RF, None, HOST_RF),
    ("rf_delayed_ack", FAULTS, RF, None, HOST_RF),
    ("rf_burst_loss", FAULTS, RF, None, HOST_RF),
    ("rf_retry_exhaustion", FAULTS, RF, None, HOST_RF),
    ("rf_link_recovery", FAULTS, RF, None, HOST_RF),
]
_REC: list[Row] = [
    ("sender_reset_start", CAMPAIGN, RF + RESETS, "interrupt", None),
    ("sender_reset_transfer", CAMPAIGN, RF + RESETS, "interrupt", None),
    ("receiver_reset", CAMPAIGN, RF + RESETS, "interrupt", None),
    ("receiver_reset_page_write", CAMPAIGN, RF + RESETS, "interrupt", None),
    ("receiver_reset_before_install", CAMPAIGN, RF + RESETS, "interrupt", None),
    ("receiver_reset_after_install", CAMPAIGN, RF + RESETS, "interrupt", None),
    (
        "receiver_power_loss",
        CAMPAIGN | {Capability.POWER_CONTROL},
        (),
        None,
        "no relay fixture on this bench",
    ),
    ("both_reset", CAMPAIGN, RF + RESETS, "interrupt", None),
    (
        "golden_recovery",
        CAMPAIGN,
        ("approved single-page APPCODE corruption",),
        "corrupt_golden",
        None,
    ),
    (
        "golden_boot_identity",
        CAMPAIGN,
        ("approved single-page APPCODE corruption",),
        "corrupt_golden",
        None,
    ),
    ("sd_removed", FAULTS, (), None, "no SD switch fixture on this bench"),
    ("sd_corrupt", FAULTS, (), None, "no SD switch fixture on this bench"),
]
_SEC: list[Row] = [
    ("forged_start", FORGED, (), None, HOST_AUTH),
    ("forged_data", FORGED, (), None, HOST_AUTH),
    ("forged_install", FORGED, (), None, HOST_AUTH),
    ("wrong_session", FORGED, (), None, HOST_AUTH),
    ("replayed_session", FORGED, (), None, HOST_AUTH),
    ("rollback_rejected", CAMPAIGN, RF, "rollback", None),
    ("same_version_rejected", CAMPAIGN, RF, "rollback", None),
    ("tampered_image", FORGED, (), None, HOST_AUTH),
    ("bootloader_unchanged", RESET, READ, "protected", None),
    ("fuses_unchanged", RESET, READ, "protected", None),
]
_INFRA = [
    "test_both_streams_are_labeled_and_captured",
    "test_timeout_kills_the_whole_process_group",
    "test_running_a_command_creates_no_files",
    "test_snapshot_rejects_wrong_serial",
    "test_framing_is_independent_of_chunk_boundaries",
    "test_queue_overflow_invalidates_the_capture",
    "test_unterminated_tail_is_flagged_partial_at_eof",
    "test_reconnect_starts_a_new_generation_and_ignores_stale_lines",
    "test_close_reaps_the_child_and_its_group",
    "test_previous_generation_success_is_ignored_and_counted",
    "test_a_truncated_chain_never_passes",
    "test_unknown_action_ordinal_is_kept_not_dropped",
    "test_nothing_observed_is_unavailable_not_zero",
    "test_any_change_to_the_plan_invalidates_an_earlier_approval",
    "test_empty_selection_is_an_error_not_a_pass",
    "test_changes_outside_the_approved_range_are_rejected",
    "test_offline_result_fails_when_artifacts_change_during_the_gate",
    "test_running_the_gate_writes_nothing",
]
CATALOG: tuple[Scenario, ...] = tuple(
    [
        *_suite("SMOKE", _SMOKE),
        *_suite("E2E", _E2E),
        *_suite("RF", _RF),
        *_suite("REC", _REC),
        *_suite("SEC", _SEC),
        *_infra(_INFRA),
    ]
)


def select(suite: str | None, case: str | None) -> tuple[Scenario, ...]:
    """Return the scenarios matching ``suite`` and ``case``; an empty selection is an error."""
    if suite is None and case is None:
        msg = "no scenario selected"
        raise ValueError(msg)
    chosen = [
        item
        for item in CATALOG
        if (
            suite is None
            or item.suite == suite
            or (suite == SELECT_ALL and item.suite != INFRA_SUITE)
        )
        and (case is None or item.case == case)
    ]
    if not chosen:
        msg = "no scenario selected"
        raise ValueError(msg)
    return tuple(chosen)


def blocked_reason(scenario: Scenario, available: frozenset[Capability]) -> str | None:
    """Name the missing capabilities, or return None when the scenario can run."""
    missing = sorted(item.value for item in scenario.requires - available)
    return f"requires {', '.join(missing)}" if missing else None


def default_capabilities(*, uart_access: bool) -> frozenset[Capability]:
    """Capabilities that follow from serial-adapter access alone; fixtures are never assumed."""
    if not uart_access:
        return frozenset()
    return frozenset({Capability.UPDI_ACCESS, Capability.UPDI_RESET})
