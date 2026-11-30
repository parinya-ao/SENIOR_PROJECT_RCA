"""Smoke scenario verdicts derived from probe findings; unobserved behavior is never a pass."""

from dataclasses import dataclass

from tools.fota_doctor import Check, Verdict

HOST = "HOST"
SENDER = "SENDER"
RECEIVER = "RECEIVER"
RUNTIME = ("SMOKE-06", "SMOKE-07", "SMOKE-08")
FINDING = {
    "SMOKE-01": (SENDER, SENDER),
    "SMOKE-02": (RECEIVER, RECEIVER),
    "SMOKE-03": (RECEIVER, "FUSE"),
    "SMOKE-04": (RECEIVER, "FLASH"),
    "SMOKE-05": (HOST, "IMAGE"),
}


@dataclass(frozen=True)
class SmokeResult:
    """One smoke scenario verdict and the evidence behind it."""

    id: str
    verdict: Verdict
    detail: str


def _finding(checks: list[Check], scope: str, name: str) -> Check | None:
    return next((item for item in checks if (item.scope, item.name) == (scope, name)), None)


def layout_blocked(checks: list[Check]) -> bool:
    """Return whether the Receiver boot layout finding is BLOCKED."""
    layout = _finding(checks, RECEIVER, "FUSE")
    return layout is not None and layout.status == Verdict.BLOCKED


def smoke_results(checks: list[Check], owners_after: list[str]) -> list[SmokeResult]:
    """Return a verdict for every smoke scenario this runner can judge."""
    results = []
    for ident, (scope, name) in FINDING.items():
        found = _finding(checks, scope, name)
        if found is None:
            results.append(SmokeResult(ident, Verdict.NOT_EXECUTED, "no probe evidence"))
        else:
            results.append(SmokeResult(ident, Verdict(found.status), found.detail))
    runtime = (
        (Verdict.BLOCKED, "Receiver boot layout is not provisioned")
        if layout_blocked(checks)
        else (Verdict.NOT_EXECUTED, "FOTA runtime commands are not executed by the smoke runner")
    )
    results.extend(SmokeResult(ident, *runtime) for ident in RUNTIME)
    shutdown = (
        SmokeResult("SMOKE-10", Verdict.FAIL, f"adapters still owned: {', '.join(owners_after)}")
        if owners_after
        else SmokeResult("SMOKE-10", Verdict.PASSED, "enrolled adapters released")
    )
    return [*results, shutdown]
