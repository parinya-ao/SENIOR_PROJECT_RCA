"""Instrument the pinned DxCore Sd2Card command path in the lab build directory."""

from pathlib import Path

Import("env")  # noqa: F821 -- provided by PlatformIO


def trace_sd2card(build_env, node):
    """Compile the upstream implementation with one observation at the response boundary."""
    source = Path(node.srcnode().get_abspath())
    original = source.read_text()
    anchor = "  return status_;\n}"
    if original.count(anchor) != 1:
        msg = f"unexpected Sd2Card command response boundary in {source}"
        raise ValueError(msg)
    instrumented = "extern void sd_lab_command(unsigned char, unsigned char);\n" + (
        original.replace(anchor, "  sd_lab_command(cmd, status_);\n" + anchor, 1)
    )
    target = Path(build_env.subst("$BUILD_DIR")) / "trace" / source.name
    target.parent.mkdir(parents=True, exist_ok=True)
    if not target.exists() or target.read_text() != instrumented:
        target.write_text(instrumented)
    build_env = build_env.Clone()
    build_env.Append(CPPPATH=[str(source.parent)])
    return build_env.Object(str(target.with_suffix(".o")), str(target))


env.AddBuildMiddleware(trace_sd2card, "*/SD/src/utility/Sd2Card.cpp")  # noqa: F821


def stack_report(build_env, node):
    """Emit stack usage for the lab TU while keeping DxCore's required LTO."""
    if Path(node.srcnode().get_abspath()) != Path(build_env["PROJECT_DIR"]) / "src/main.cpp":
        return node
    checked = build_env.Clone()
    checked.ProcessUnFlags("-flto")
    checked.Append(CCFLAGS=["-fno-lto"])
    return checked.Object(node)


env.AddBuildMiddleware(stack_report, "*/main.cpp")  # noqa: F821
env.Append(LINKFLAGS=["-Wl,-Map,$BUILD_DIR/firmware.map"])  # noqa: F821
