"""PlatformIO post-link FOTA section and vector checks."""

import sys
from pathlib import Path

Import("env")
sys.path.insert(0, env["PROJECT_DIR"])

from tools.config.fota_artifacts import CONFIG, inspect_elf
from tools.config.fota_config import load


def gate(source, target, env):
    """Fail the build as soon as a linked image violates its Flash contract."""
    loads, memory = inspect_elf(Path(str(target[0])), env.WhereIs("avr-objdump"), env["PIOENV"], load(CONFIG))
    print(f"FOTA {env['PIOENV']}: {len(memory)} flash load bytes in {len(loads)} sections")


env.AddPostAction("$BUILD_DIR/${PROGNAME}.elf", gate)
