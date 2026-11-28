"""The one provenance banner every generated file starts with."""


def banner(fingerprint: str, commit: str, prefix: str = "//") -> str:
    """Return the banner naming the canonical source, its digest and upstream commit."""
    return (
        f"{prefix} GENERATED; DO NOT EDIT. Source: POC_protocol_FOTA/config/config.toml\n"
        f"{prefix} Generator: tools/generation\n"
        f"{prefix} Source SHA256: {fingerprint}\n"
        f"{prefix} Upstream commit: {commit}\n"
    )
