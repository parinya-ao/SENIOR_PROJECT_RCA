"""Evidence directory with logged subprocess execution and enrolled-port ownership checks."""

import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path

from tools.device_detection.hardware_registry import hardware_ports

ROOT = Path(__file__).resolve().parents[2]
FUSER_UNUSED = 1  # fuser exits 1 when no process holds the port


def enrolled_ports() -> Mapping[str, str]:
    """Load stable port hints from this repository's hardware registry."""
    return hardware_ports(ROOT / "hardware" / "enrollment.toml")


class ProofRun:
    """One evidence directory; every command's output and exit code is journaled."""

    def __init__(self, run_dir: Path) -> None:
        """Create the directory; an existing one is never reused."""
        self.run_dir = run_dir
        self.run_dir.mkdir(parents=True, exist_ok=False)

    def command(
        self, name: str, argv: list[str], timeout: int | None = None
    ) -> tuple[int, bytes, bytes]:
        """Run one bounded command, log it, and return its exit code and output."""
        try:
            result = subprocess.run(  # noqa: S603 -- argv list, no shell
                argv, cwd=ROOT, capture_output=True, timeout=timeout, check=False
            )
            code, stdout, stderr = result.returncode, result.stdout, result.stderr
        except subprocess.TimeoutExpired as exc:
            code = 124
            stdout = exc.stdout or b""
            stderr = exc.stderr or b""
        except OSError as exc:
            code = 127
            stdout = b""
            stderr = f"{type(exc).__name__}: {exc}\n".encode()
        (self.run_dir / f"{name}.stdout.log").write_bytes(stdout)
        (self.run_dir / f"{name}.stderr.log").write_bytes(stderr)
        print(f"{name}: exit {code}")
        if stdout:
            print(stdout.decode(errors="replace"), end="")
        if stderr:
            print(stderr.decode(errors="replace"), end="", file=sys.stderr)
        return code, stdout, stderr

    def note(self, name: str, content: str) -> None:
        """Persist and print one evidence note."""
        (self.run_dir / name).write_bytes(content.encode())
        print(content, end="")


def check_port_owners(proof: ProofRun, stage: str) -> list[str]:
    """Return roles whose enrolled port is held by another process."""
    results = [
        (role, proof.command(f"{stage}-{role}-owners", ["fuser", port])[0])
        for role, port in enrolled_ports().items()
    ]
    return [role for role, code in results if code != FUSER_UNUSED]
