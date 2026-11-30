"""PlatformIO post-link hook (SCons globals); checks live in ``tools.build.postbuild``."""

import sys
from pathlib import Path

Import("env")  # noqa: F821 -- injected by SCons
sys.path.insert(0, env["PROJECT_DIR"])  # noqa: F821

from tools.build.postbuild import verify  # noqa: E402


def gate(source, target, env):  # noqa: ANN001, ANN201, ARG001 -- SCons callback
    """Print the verified load summary of the freshly linked ELF."""
    elf = Path(str(target[0]))
    print(verify(Path(env["PROJECT_DIR"]), env["PIOENV"], elf, env.WhereIs("avr-objdump")))


env.AddPostAction("$BUILD_DIR/${PROGNAME}.elf", env.Action(gate, "Verifying linked image $TARGET"))  # noqa: F821
