"""Only sensitive fields are redacted; public digests, serials and build ids stay readable."""

import pytest

from tools.device_detection.firmware_events import redact

KEY = "a1" * 32


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        (f"key={KEY}", "key=<redacted>"),
        (f"device_key: {KEY}", "device_key: <redacted>"),
        (f'{{"hmac_key": "{KEY}"}}', '{"hmac_key": "<redacted>"}'),
        (f"USERROW secret={KEY} ok", "USERROW secret=<redacted> ok"),
        (f"Token = {KEY}", "Token = <redacted>"),
        (f"usersig={KEY}", "usersig=<redacted>"),
    ],
)
def test_sensitive_fields_lose_their_value(line: str, expected: str) -> None:
    """The field name stays; the value goes."""
    assert redact(line) == expected


@pytest.mark.parametrize(
    "line",
    [
        f"Approval digest {KEY}",
        f"BUILD_ID={KEY}",
        f"CONFIG_FINGERPRINT={KEY}",
        "serial 42032240221023150129012600000000 signature 1e970a",
        f"sha256={KEY}",
        "key_version=1",
        "key_bytes=32",
        "[RECEIVER] FOTA_ACTIVE 0000002A",
    ],
)
def test_public_values_are_kept_even_when_they_look_like_keys(line: str) -> None:
    """A long hexadecimal value alone is never a reason to hide it."""
    assert redact(line) == line
