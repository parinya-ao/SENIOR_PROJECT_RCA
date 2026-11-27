"""Fail the FOTA boot build when its image cannot fit the BOOT region."""

import subprocess
import sys
from pathlib import Path

Import("env")
sys.path.insert(0, env["PROJECT_DIR"])
from tools.config import fota_config


def gate(source, target, env):
    config = fota_config.load(Path(env["PROJECT_DIR"]) / "config/config.toml")
    limit = config["fota"]["bootloader"]["app_start"]
    report = subprocess.check_output([env.subst("$SIZETOOL"), "-B", str(target[0])], text=True).splitlines()[1].split()
    used = int(report[0]) + int(report[1])
    print(f"FOTA BOOT image {used} bytes of {limit}")
    if used > limit:
        raise SystemExit(f"BLOCKED: BOOT image {used} bytes exceeds the {limit} byte BOOT region before APP_START")


env.AddPostAction("$BUILD_DIR/${PROGNAME}.elf", gate)
