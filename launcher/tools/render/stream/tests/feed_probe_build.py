"""Builds feed_probe.c's stream_feed_probe for the tests that feed recordings to the stream provider."""
import os
import pathlib
import subprocess

PROJECT = pathlib.Path(__file__).resolve().parent


def build_feed_probe(out, asan=False):
    """The probe built into `out`, with AddressSanitizer when `asan`; raises with the build's tail on failure."""
    for command in (["cmake", "-S", str(PROJECT), "-B", str(out), f"-DSTREAM_FEED_ASAN={'ON' if asan else 'OFF'}"],
                    ["cmake", "--build", str(out), "--target", "stream_feed_probe", "--parallel"]):
        run = subprocess.run(command, capture_output=True, text=True, timeout=900)
        if run.returncode:
            raise RuntimeError((run.stdout + run.stderr)[-2000:])
    return pathlib.Path(out) / ("stream_feed_probe.exe" if os.name == "nt" else "stream_feed_probe")
