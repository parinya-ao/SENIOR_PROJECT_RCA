"""PlatformIO pre-build hook (SCons globals); decisions live in ``tools.build.prebuild``."""

import os
import sys
from pathlib import Path

Import("env")  # noqa: F821 -- injected by SCons
sys.path.insert(0, env["PROJECT_DIR"])  # noqa: F821

from tools.build.prebuild import plan  # noqa: E402

ROOT = Path(env["PROJECT_DIR"])  # noqa: F821
build = plan(ROOT, env["PIOENV"], os.environ)  # noqa: F821
defines = [("LORA_BUILD_ID", '\\"' + build.build_id + '\\"')]
if build.led_interval_ms is not None:
    defines.append(("FOTA_LED_INTERVAL_MS", str(build.led_interval_ms)))
env.Append(CPPDEFINES=defines, LINKFLAGS=["-Wl,-Map,$BUILD_DIR/firmware.map"])  # noqa: F821
identity = Path(env.subst("$BUILD_DIR")) / "build_identity.txt"  # noqa: F821
identity.parent.mkdir(parents=True, exist_ok=True)
identity.write_text(f"{build.build_id}\nversion={build.version}\nbehavior={build.behavior}\n")

FIRST_PARTY = tuple(f"/src/{part}/" for part in ("sender", "receiver", "shared"))
# SDK headers branch on unset switches before their pragmas apply.
NO_UNDEF = ("main.cpp", "fota_app.cpp", "fota_boot_app.cpp")


def strict(build_env, node):  # noqa: ANN001, ANN201 -- SCons callback
    """Keep compiler diagnostics enabled for first-party sources only."""
    path = str(node).replace("\\", "/")
    if "libdeps" in path or not any(part in path for part in FIRST_PARTY):
        return node
    checked = build_env.Clone()
    checked.ProcessUnFlags("-w -fpermissive -Wno-error=narrowing")
    if Path(path).name in NO_UNDEF:
        checked.ProcessUnFlags("-Wundef")
    return checked.Object(node)


env.AddBuildMiddleware(strict)  # noqa: F821
