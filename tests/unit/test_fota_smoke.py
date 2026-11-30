"""Smoke verdicts come only from the probe evidence they depend on."""

from tools.fota_doctor import Check, Verdict
from tools.fota_smoke import smoke_results


def check(status: Verdict, scope: str, name: str) -> Check:
    """One probe finding."""
    return Check(status, name, "detail", scope)


def good_probe() -> list[Check]:
    """Every probe finding passing."""
    return [
        check(Verdict.PASSED, "HOST", "IMAGE"),
        check(Verdict.PASSED, "SENDER", "SENDER"),
        check(Verdict.PASSED, "RECEIVER", "RECEIVER"),
        check(Verdict.PASSED, "RECEIVER", "FLASH"),
        check(Verdict.PASSED, "RECEIVER", "FUSE"),
    ]


def verdicts(checks: list[Check], owners: list[str]) -> dict[str, Verdict]:
    """Map scenario id to verdict."""
    return {item.id: item.verdict for item in smoke_results(checks, owners)}


def test_passing_probe_passes_the_scenarios_it_proves() -> None:
    """Identity, fuses, layout, artifacts and shutdown follow the evidence."""
    result = verdicts(good_probe(), [])
    assert [result[f"SMOKE-0{n}"] for n in (1, 2, 3, 4, 5)] == [Verdict.PASSED] * 5
    assert result["SMOKE-10"] is Verdict.PASSED


def test_runtime_scenarios_are_not_executed_even_when_the_probe_passes() -> None:
    """Nothing is claimed about FOTA runtime behavior that was not observed."""
    result = verdicts(good_probe(), [])
    for scenario in ("SMOKE-06", "SMOKE-07", "SMOKE-08"):
        assert result[scenario] is Verdict.NOT_EXECUTED


def test_blocked_receiver_layout_blocks_fuses_and_dependent_scenarios() -> None:
    """The BOOTSIZE blocker propagates to everything that needs a bootloader."""
    probe = good_probe()
    probe[4] = check(Verdict.BLOCKED, "RECEIVER", "FUSE")
    result = verdicts(probe, [])
    assert result["SMOKE-03"] is Verdict.BLOCKED
    for scenario in ("SMOKE-06", "SMOKE-07", "SMOKE-08"):
        assert result[scenario] is Verdict.BLOCKED
    assert result["SMOKE-01"] is Verdict.PASSED


def test_missing_evidence_is_not_a_pass() -> None:
    """With no probe at all, nothing passes."""
    result = verdicts([], [])
    assert Verdict.PASSED not in {result[f"SMOKE-0{n}"] for n in (1, 2, 3, 4, 5)}


def test_held_adapters_fail_clean_shutdown() -> None:
    """A port still owned after the run is a failure."""
    assert verdicts(good_probe(), ["gateway"])["SMOKE-10"] is Verdict.FAIL
