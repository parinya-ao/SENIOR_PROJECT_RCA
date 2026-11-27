"""PlatformIO pre-build validation and deterministic generation."""

import os
import hashlib
import sys
from pathlib import Path

Import("env")
sys.path.insert(0, env["PROJECT_DIR"])
import json

from tools.config.generate_lora_config import _write_atomic, digest, load_radio_profile, prepare_build_inputs
from tools.config.validate_lora_ssot import load

prepare_build_inputs()
ROOT = Path(env["PROJECT_DIR"])
config = load(ROOT / "config/lora_system.toml")
radio = load_radio_profile(ROOT / "config/radio_915.toml")
power_candidates = {
    "sender_hello_5dbm": "sender_hello",
    "receiver_5dbm": "receiver",
}
base_environment = power_candidates.get(env["PIOENV"], env["PIOENV"])
roles_by_environment = {
    environment: role
    for role, environments in radio["environments"].items()
    for environment in environments
}
roles_by_environment.update(
    {
        f"{role}_arq{suffix}": role
        for role in ("sender", "receiver")
        for suffix in ("", "_test", "_radio_only", "_radio_only_reverse")
    }
)
roles_by_environment.update({role + "_reverse_raw": role for role in ("sender", "receiver")})
FOTA_APP_VERSIONS = {"receiver_fota": 1, "receiver_fota_v2": 2, "receiver_fota_golden": 0}
FOTA_ROLES = {"sender_fota": "sender", "receiver_fota_boot": "receiver", **dict.fromkeys(FOTA_APP_VERSIONS, "receiver")}
roles_by_environment.update(FOTA_ROLES)
try:
    role = roles_by_environment[base_environment]
except KeyError as error:
    msg = f"PlatformIO environment has no radio role: {env['PIOENV']}"
    raise ValueError(msg) from error
board = config[f"{role}_board"]
if env["PIOENV"] not in FOTA_ROLES and int(env.GetProjectOption("board_build.text_section_start"), 0) != board["image_start"]:
    msg = "PlatformIO parsed a stale image start; run generation and rebuild"
    raise ValueError(msg)
flags = env.GetProjectOption("build_flags")
power_flags = [flag for flag in flags if flag.startswith("-DLORA_TEST_TX_POWER_DBM")]
if power_flags != (["-DLORA_TEST_TX_POWER_DBM=5"] if env["PIOENV"] in power_candidates else []):
    msg = "TX power override is restricted to the two +5 dBm comparison targets"
    raise ValueError(msg)
for flag in flags:
    if "-DHELLO_RF_" in flag and not flag.startswith("-DHELLO_RF_DIAGNOSTIC_ONLY="):
        msg = f"Conflicting radio macro: {flag}; configure config/radio_915.toml"
        raise ValueError(msg)
    if flag.startswith(("-DLORA_ROLE_SENDER", "-DLORA_ROLE_RECEIVER")):
        msg = f"Role is generated from config/radio_915.toml: {flag}"
        raise ValueError(msg)
if env["PIOENV"] in FOTA_ROLES:
    from tools.config import fota_config
    fota = fota_config.load(ROOT / "config/config.toml")
    if (ROOT / "generated/fota_platformio.ini").read_text() != fota_config.render_ini(fota):
        raise ValueError("stale FOTA PlatformIO layout; run tools/config/fota_config.py")
    rendered = fota_config.render(fota)
    generated = ROOT / "generated/protocol_constants.h"
    if not generated.exists() or generated.read_text() != rendered:
        _write_atomic(generated, rendered)
    if env["PIOENV"] == "sender_fota":
        address = fota["fota"]["image"]["flash_address"]
        env.Append(LINKFLAGS=[f"-Wl,--section-start=.fota_image=0x{address:X}", "-Wl,--undefined=kFotaImage"])
    else:
        application = env["PIOENV"] != "receiver_fota_boot"
        section = "app" if application else "boot"
        board_header = (ROOT / "include/generated/lora_receiver_board.h").read_text()
        _write_atomic(
            ROOT / f"generated/fota_layout/{section}/generated/lora_receiver_board.h",
            fota_config.render_layout(board_header, fota, application=application),
        )
        if application:
            version, profile, interval = fota_config.application_profile(
                fota, FOTA_APP_VERSIONS[env["PIOENV"]],
                os.environ.get("IWING_FOTA_VERSION") if env["PIOENV"] == "receiver_fota_v2" else None,
            )
            env.Append(CPPDEFINES=[("FOTA_LED_INTERVAL_MS", interval)])
defines = [(f"LORA_ROLE_{role.upper()}", 1)]
if role == "receiver":
    defines.append(("LORA_RECEIVER_BOARD", 1))
env.Append(CPPDEFINES=defines, LINKFLAGS=["-Wl,-Map,$BUILD_DIR/firmware.map"])
if env.GetProjectOption("build_type") == "release":
    env.Append(LINKFLAGS=["-Wl,--strip-debug"])
manifest = json.loads((ROOT / "generated/lora_manifest.json").read_text())
identity = Path(env.subst("$BUILD_DIR")) / "lora_build_identity.h"
build_id = manifest["environments"].get(base_environment, {}).get("build_id")
if env["PIOENV"] in power_candidates:
    shared = dict(manifest["shared"], radio=dict(manifest["shared"]["radio"], tx_power_dbm=5))
    fingerprint = digest(shared)
    build_id = digest({"base_build_id": build_id, "shared_fingerprint": fingerprint})
    env.Append(CPPDEFINES=[("LORA_TEST_CONFIG_FINGERPRINT", '\\"' + fingerprint + '\\"')])
if env["PIOENV"] in FOTA_ROLES:
    payload_sha = None
    if env["PIOENV"] == "sender_fota":
        payload_sha = hashlib.sha256((ROOT / "generated/fota_v2_image.bin").read_bytes()).hexdigest()
    build_id = digest({
        "environment": env["PIOENV"], "fota": fota, "radio": manifest["shared"],
        "version": version if env["PIOENV"] in FOTA_APP_VERSIONS else None,
        "payload_sha256": payload_sha,
    })
elif build_id is None:
    arq = json.loads((ROOT / "generated/arq_manifest.json").read_text())
    build_id = digest({"environment": env["PIOENV"], "arq": arq})
contents = '#pragma once\n#define LORA_BUILD_ID "' + build_id + '"\n'
_write_atomic(identity, contents)
# The identity must affect SCons' compile signature, including incremental builds.
env.Append(CPPDEFINES=[("LORA_BUILD_ID", '\\"' + build_id + '\\"')])


def checked_cpp(build_env, node):
    """Enable strict diagnostics on migrated modules without changing vendor flags."""
    checked = build_env.Clone()
    checked.ProcessUnFlags("-w -fpermissive -Wno-error=narrowing")
    checked.Append(CCFLAGS=["-Wall", "-Wextra", "-Wshadow", "-Wconversion", "-Wsign-conversion"])
    return checked.Object(node)


def strict_fota_cpp(build_env, node):
    """Keep compiler diagnostics enabled for first-party FOTA sources."""
    checked = build_env.Clone()
    checked.ProcessUnFlags("-w -fpermissive -Wno-error=narrowing")
    if Path(str(node)).name in ("main.cpp", "fota_app.cpp", "fota_boot_app.cpp"):
        # SDK headers branch on unset preprocessor switches before pragmas apply.
        checked.ProcessUnFlags("-Wundef")
    return checked.Object(node)


if env["PIOENV"] in FOTA_ROLES:
    for source in (
        "*src/shared/fota/*.cpp",
        "*src/receiver/fota_app.cpp",
        "*src/receiver/fota_receiver.cpp",
        "*src/receiver/bootloader/fota_*.cpp",
        "*src/receiver/appcode/main.cpp",
        "*src/sender/fota_*.cpp",
        "*src/sender/sender_store.cpp",
        "*src/sender/appcode/main.cpp",
    ):
        env.AddBuildMiddleware(strict_fota_cpp, source)


for source in ("src/shared/radio_protocol/ssot_codec.cpp", "src/shared/arq/codec.cpp", "src/shared/arq/sender.cpp", "src/shared/arq/receiver.cpp", "src/shared/radio_protocol/ssot_session.cpp", "src/shared/radio_protocol/ssot_control_input.cpp",
               "src/shared/arq/commands.cpp", "src/shared/arq/diagnostics.cpp"):
    env.AddBuildMiddleware(checked_cpp, "*" + source)
