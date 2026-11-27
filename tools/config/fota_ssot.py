"""Check FOTA configuration contracts and inventory tracked Markdown consumers."""

import argparse
import json
import re
import subprocess
from pathlib import Path
from urllib.parse import unquote

from tools.config.fota_artifacts import ARTIFACTS, ROOT

LINK = re.compile(r"!?\[[^]\n]*\]\(([^)\s]+)|^\[[^]\n]+\]:\s*(\S+)", re.MULTILINE)
BOOT_GUIDE = "src/receiver/bootloader/README.md"
PIN_AUDIT = "PIN_MAPPING_AUDIT.md"
MDBOOK = "mdbook"
SCHEME_SEPARATOR = ":"


def _git(*args: str) -> str:
    return subprocess.check_output(["git", *args], cwd=ROOT, text=True)  # noqa: S603, S607


def _links(path: str, text: str) -> set[str]:
    result = set()
    for inline, reference in LINK.findall(text):
        target = unquote((inline or reference).strip("<>").split("#", 1)[0])
        if target and SCHEME_SEPARATOR not in target and not target.startswith("//"):
            destination = (ROOT / Path(path).parent / target).resolve()
            if destination.is_relative_to(ROOT):
                result.add(destination.relative_to(ROOT).as_posix())
    return result


def _scope(path: str) -> str:
    if path == PIN_AUDIT:
        return "schematic provenance"
    if path.startswith((".agents/", ".claude/")) or Path(path).name.startswith("AGENTS"):
        return "agent instructions"
    if path.startswith("third_party/"):
        return "vendor documentation"
    if path.startswith(("docs/diagnostics/", "docs/migration/", "docs/refactoring/")):
        return "historical engineering evidence"
    return "project documentation"


def audit(base: str) -> None:
    """Write the source inventory, local link evidence and mdBook diff."""
    paths = _git("ls-files", "-z").rstrip("\0").split("\0")
    tracked = set(paths)
    markdown = [path for path in paths if path.lower().endswith(".md")]
    edges = {path: _links(path, (ROOT / path).read_text()) for path in markdown}
    inventory = [
        {
            "path": path,
            "purpose": _scope(path),
            "consumers": [name for name, links in edges.items() if path in links],
            "local_targets": sorted(edges[path]),
        }
        for path in markdown
    ]
    changed_paths = _git("diff", "--name-only", base).splitlines()
    mdbook = [
        path
        for path in changed_paths
        if Path(path).name in ("book.toml", "SUMMARY.md")
        or MDBOOK in (part.lower() for part in Path(path).parts)
    ]
    missing = {
        name: sorted(link for link in links if not (ROOT / link).exists())
        for name, links in edges.items()
    }
    missing = {name: links for name, links in missing.items() if links}
    new_broken = {
        name: sorted(set(missing[name]) - _links(name, _git("show", f"{base}:{name}")))
        for name in missing
        if name in changed_paths
    }
    new_broken = {name: links for name, links in new_broken.items() if links}
    check = {
        "baseline": base,
        "inventory": inventory,
        "inherited_missing_links": missing,
        "new_missing_links": new_broken,
        "mdbook_changes": mdbook,
        "removed": [],
        "replacements": {
            "README.md": "Use config/config.toml and Mise entry points",
            BOOT_GUIDE: "Use the configured FOTA layout and preserve the legacy fixture",
        },
        "pin_mapping_audit_retained": PIN_AUDIT in tracked and (ROOT / PIN_AUDIT).is_file(),
    }
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    report = ARTIFACTS / "ssot_cleanup.json"
    report.write_text(json.dumps(check, indent=2) + "\n")
    if mdbook or new_broken or not check["pin_mapping_audit_retained"]:
        msg = f"FOTA documentation contract failed; see {report}"
        raise ValueError(msg)
    print(f"{len(markdown)} tracked Markdown files inventoried, {len(mdbook)} mdBook changes")


def main() -> None:
    """Check the documentation scope against the pre-FOTA baseline."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", default="fcbdfaa")
    audit(parser.parse_args().base)


if __name__ == "__main__":
    main()
