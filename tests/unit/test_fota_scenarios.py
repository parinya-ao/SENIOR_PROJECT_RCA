"""The scenario catalog is complete, selectable and honest about missing capabilities."""

from pathlib import Path

import pytest

from tools.fota_scenarios import (
    CATALOG,
    Capability,
    blocked_reason,
    default_capabilities,
    select,
)

EXPECTED = {
    "smoke": [f"SMOKE-{n:02d}" for n in range(1, 11)],
    "e2e": [f"E2E-{n:02d}" for n in range(1, 11)],
    "rf": [f"RF-{n:02d}" for n in range(1, 11)],
    "recovery": [f"REC-{n:02d}" for n in range(1, 13)],
    "security": [f"SEC-{n:02d}" for n in range(1, 11)],
    "infra": [f"INFRA-{n:02d}" for n in range(1, 19)],
}
EVERYTHING = frozenset(Capability)


def test_catalog_holds_every_required_scenario() -> None:
    """Every scenario of the specification exists exactly once in its suite."""
    for suite, ids in EXPECTED.items():
        assert [item.id for item in CATALOG if item.suite == suite] == ids
    assert len({item.id for item in CATALOG}) == len(CATALOG)


def test_suite_selection_returns_that_suite_and_all_excludes_host_only_infra() -> None:
    """All hardware suites together never include the host-only infrastructure tests."""
    assert [item.id for item in select("smoke", None)] == EXPECTED["smoke"]
    everything = {item.id for item in select("all", None)}
    assert "INFRA-01" not in everything
    assert {"SMOKE-01", "E2E-01", "RF-01", "REC-01", "SEC-01"} <= everything


def test_case_selection_uses_the_documented_case_names() -> None:
    """The four documented focused cases select one scenario each."""
    assert [item.id for item in select(None, "happy_path")] == ["E2E-01"]
    assert [item.id for item in select(None, "duplicate_install")] == ["E2E-08"]
    assert [item.id for item in select(None, "receiver_reset")] == ["REC-03"]
    assert [item.id for item in select(None, "rollback_rejected")] == ["SEC-06"]


@pytest.mark.parametrize(("suite", "case"), [(None, None), ("nope", None), (None, "nope")])
def test_empty_selection_is_an_error_not_a_pass(suite: str | None, case: str | None) -> None:
    """Selecting nothing must never look like success."""
    with pytest.raises(ValueError, match="no scenario selected"):
        select(suite, case)


def test_scenario_without_the_required_fixture_is_blocked_with_the_reason() -> None:
    """A scenario that needs unavailable hardware is blocked, naming the capability."""
    duplicate_data = select(None, "e2e_duplicate_data")[0]
    reason = blocked_reason(duplicate_data, EVERYTHING - {Capability.FAULT_INJECTION})
    assert reason is not None
    assert "fault_injection" in reason
    assert blocked_reason(duplicate_data, EVERYTHING) is None


def test_only_real_fixtures_are_assumed_available_by_default() -> None:
    """No relay, fault injector or alternative-key fixture is assumed to exist."""
    assumed = default_capabilities(uart_access=True)
    assert Capability.POWER_CONTROL not in assumed
    assert Capability.FAULT_INJECTION not in assumed
    assert Capability.ALT_AUTH_KEYS not in assumed
    assert Capability.UPDI_ACCESS in assumed
    assert default_capabilities(uart_access=False) == frozenset()


def test_every_scenario_states_its_operations_and_verdict_source() -> None:
    """Runnable scenarios declare operations; blocked ones explain what covers them."""
    for item in CATALOG:
        if item.suite == "infra":
            assert item.host_coverage
        elif item.executor:
            assert item.operations
        else:
            assert item.host_coverage or item.requires


def test_every_host_coverage_reference_names_an_existing_test() -> None:
    """Infrastructure scenarios point at tests that exist, not at intentions."""
    sources = "\n".join(path.read_text() for path in Path(__file__).parents[1].rglob("test_*.py"))
    for item in CATALOG:
        if item.suite == "infra":
            assert f"def {item.host_coverage}(" in sources
