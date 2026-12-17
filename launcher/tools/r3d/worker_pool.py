"""What the bakers share with the stage scheduler: the process pool every tool pool starts from, a worker's
proportional resident bytes, and the step recorder that records nothing. Admission (process_budget.py) stays out
of the bakers' code, so its estimates never move a bake key."""
import concurrent.futures
import contextlib
import multiprocessing
import os
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[3] / "scripts/lib"))
from process_tree import end_with_parent  # noqa: E402


def worker_pool(max_workers=None, initializer=None, initargs=(), context=None):
    """A process pool whose workers end with this process (spawn unless `context` is given).

    Every pool in the tools starts here, so none can miss the parent-death hook."""
    # Python before 3.13 ignores the interpreter's CPU override.
    limit = os.environ.get("PYTHON_CPU_COUNT", "")
    if limit.isdecimal() and int(limit) > 0:
        max_workers = int(limit) if max_workers is None else min(max_workers, int(limit))
    return concurrent.futures.ProcessPoolExecutor(max_workers, mp_context=context or multiprocessing.get_context("spawn"),
                                                  initializer=_pool_worker_init, initargs=(initializer, initargs))


def _pool_worker_init(initializer, initargs):
    end_with_parent()
    if initializer is not None:
        initializer(*initargs)


def pss_bytes(pid):
    """Proportional resident bytes; zero when procfs PSS is unavailable."""
    try:
        return next(int(line.split()[1]) * 1024
                    for line in pathlib.Path(f"/proc/{pid}/smaps_rollup").read_text().splitlines()
                    if line.startswith("Pss:"))
    except (OSError, StopIteration):
        return 0


class NullRecorder:
    def step(self, *args, **kwargs):
        return contextlib.nullcontext({})


NULL_RECORDER = NullRecorder()
