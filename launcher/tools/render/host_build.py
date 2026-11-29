"""Build a host renderer using its shell entry point."""
import pathlib
import shutil
import subprocess

BUILD_TIMEOUT = 900
OUTPUT_TAIL = 2000
BUILT_PREFIX = "built "


def build_host(script, out, *args, cwd=None) -> pathlib.Path:
    """Return the executable named by the host script's build output."""
    shell = shutil.which("sh") or shutil.which("bash")
    result = subprocess.run([shell, script, *args, "--build-only", "-o", out], cwd=cwd,
                            capture_output=True, text=True, timeout=BUILD_TIMEOUT)
    if not result.returncode:
        for line in reversed(result.stdout.splitlines()):
            if line.startswith(BUILT_PREFIX) and (binary := line.removeprefix(BUILT_PREFIX).strip()):
                return pathlib.Path(binary)
    tail = (result.stdout + result.stderr)[-OUTPUT_TAIL:]
    raise RuntimeError(f"{script} --build-only failed (exit {result.returncode}):\n{tail}")
