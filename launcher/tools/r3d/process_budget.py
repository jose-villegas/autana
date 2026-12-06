"""Process admission against available host, cgroup and device memory."""
import concurrent.futures
import functools
import multiprocessing
import os
import pathlib
import subprocess
import time
import threading
import traceback
import signal
import sys
import ctypes
import contextlib
from collections import deque

GIB = 1024 ** 3
WSL_MEMORY_REQUIRED_BYTES = 6 * GIB
WINDOWS_MEMORY_REQUIRED_BYTES = 2 * GIB
# Estimates are (WSL RSS, GPU reserved, cgroup bytes), re-derived from workers' logged peaks.
# The prepare estimate covers the process that traces the reference poses.
FLOORS = (GIB, GIB // 2, GIB // 4)
FIT_BYTES = (22 * GIB // 10, 7 * GIB // 10, 22 * GIB // 10)
PREPARE_BYTES = (21 * GIB // 4, 0, 21 * GIB // 4)
BAKE_BYTES = (17 * GIB // 4, 0, 17 * GIB // 4)
MEASURE_BYTES = (3 * GIB // 2, 128 * 1024 ** 2, 3 * GIB // 2)
SMOKE_PREPARE_BYTES = (2 * GIB, 0, 2 * GIB)
GPU_QUERY_FAILURE_SECONDS = 300
GPU_QUERY_LOG_SECONDS = 60
_task_reservation = None


def task_reservation():
    return _task_reservation


def meminfo_bytes(text=None):
    return {line.split(':')[0]: int(line.split()[1]) * 1024
            for line in (pathlib.Path('/proc/meminfo').read_text() if text is None else text).splitlines()
            if line.startswith(('MemAvailable:', 'MemTotal:'))}


def worker_capacity(available, estimates, floors, cores):
    """Number of additional workers whose projected allocation preserves every floor."""
    if not len(available) == len(estimates) == len(floors) or cores < 0:
        raise ValueError("invalid resource dimensions or core count")
    count = cores
    for free, estimate, floor in zip(available, estimates, floors):
        if estimate < 0 or floor < 0:
            raise ValueError("negative estimate or floor")
        if free < floor:
            return 0
        if estimate:
            count = min(count, max(0, (free - floor) // estimate))
    return int(count)


def available_bytes(gpu=False):
    unlimited = 1 << 60
    wsl = meminfo_bytes()['MemAvailable']
    device = unlimited
    if gpu:
        rows = subprocess.check_output(["nvidia-smi", "--query-gpu=memory.free", "--format=csv,noheader,nounits"], timeout=10).decode()
        device = int(rows.splitlines()[0]) * 1024 ** 2
    cgroup = unlimited
    for line in pathlib.Path("/proc/self/cgroup").read_text().splitlines():
        if line.startswith("0::"):
            directory = pathlib.Path("/sys/fs/cgroup") / line[3:].lstrip("/")
            while directory != pathlib.Path("/sys/fs"):
                maximum = directory / "memory.max"
                if maximum.exists() and maximum.read_text().strip() != "max":
                    cgroup = min(cgroup, int(maximum.read_text()) - int((directory / "memory.current").read_text()))
                directory = directory.parent
    return wsl, device, cgroup


def cores_available():
    return len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else os.cpu_count() or 1


def projected_available(available, workers):
    """Subtract each worker's not-yet-resident estimate."""
    return tuple(free - sum(max(0, estimate[index] - resident[index]) for estimate, resident in workers)
                 for index, free in enumerate(available))


def status_bytes(pid, field):
    try:
        return next(int(line.split()[1]) * 1024
                    for line in pathlib.Path(f"/proc/{pid}/status").read_text().splitlines()
                    if line.startswith(field + ":"))
    except (OSError, StopIteration):
        return 0


class QueryFailures:
    """Consecutive failed memory queries: when to warn, and when the window has run out."""

    def __init__(self):
        self.since = None
        self.warned = None

    def failed(self, now):
        if self.since is None:
            self.since = now
        expired = now - self.since >= GPU_QUERY_FAILURE_SECONDS
        warn = self.warned is None or now - self.warned >= GPU_QUERY_LOG_SECONDS
        if warn:
            self.warned = now
        return expired, warn

    def recovered(self):
        self.since = self.warned = None


def pss_bytes(pid):
    """Proportional resident bytes; zero when procfs PSS is unavailable."""
    try:
        return next(int(line.split()[1]) * 1024
                    for line in pathlib.Path(f"/proc/{pid}/smaps_rollup").read_text().splitlines()
                    if line.startswith("Pss:"))
    except (OSError, StopIteration):
        return 0


def resident_bytes(pid, gpu):
    rss = status_bytes(pid, "VmRSS")
    return rss, gpu.get(pid, 0), rss


def gpu_resident_bytes():
    gpu = {}
    if pathlib.Path("/proc").exists():
        rows = subprocess.check_output(["nvidia-smi", "--query-compute-apps=pid,used_memory",
                                        "--format=csv,noheader,nounits"], timeout=10).decode()
        for row in rows.splitlines():
            fields = row.split(",")
            if len(fields) == 2 and fields[1].strip().isdigit():
                gpu[int(fields[0])] = int(fields[1]) * 1024 ** 2
    return gpu


# Windows access rights and wait bound for watching the parent process (winnt.h, winbase.h).
_SYNCHRONIZE = 0x00100000
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_WAIT_INFINITE = 0xFFFFFFFF
# Exit status of a Windows worker whose parent is gone: Linux's SIGKILL has no Windows counterpart.
PARENT_GONE_EXIT_CODE = 1


def parent_death_signal(parent_pid):
    """End this worker the moment `parent_pid` dies, so a killed run leaves no workers behind.

    Linux arms PR_SET_PDEATHSIG. Windows has no such flag: a daemon thread waits on the
    parent's process handle and exits the worker when it is signalled."""
    if sys.platform == "linux":
        library = ctypes.CDLL(None, use_errno=True)
        if library.prctl(1, signal.SIGKILL, 0, 0, 0) != 0:
            raise OSError(ctypes.get_errno(), "PR_SET_PDEATHSIG failed")
        if os.getppid() != parent_pid:
            os.kill(os.getpid(), signal.SIGKILL)
    elif sys.platform == "win32":
        _exit_with_parent_windows(parent_pid)


def _exit_with_parent_windows(parent_pid):
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.GetProcessTimes.argtypes = (wintypes.HANDLE,) + (ctypes.POINTER(wintypes.FILETIME),) * 4
    kernel32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)

    def created(handle):
        times = [wintypes.FILETIME() for _ in range(4)]
        if not kernel32.GetProcessTimes(handle, *(ctypes.byref(t) for t in times)):
            return None
        return times[0].dwHighDateTime << 32 | times[0].dwLowDateTime

    parent = kernel32.OpenProcess(_SYNCHRONIZE | _PROCESS_QUERY_LIMITED_INFORMATION, False, parent_pid)
    parent_created = created(parent) if parent else None
    # A parent created after this worker is another process that reused a dead parent's id.
    if parent_created is None or parent_created > created(kernel32.GetCurrentProcess()):
        os._exit(PARENT_GONE_EXIT_CODE)

    def wait_for_parent():
        kernel32.WaitForSingleObject(parent, _WAIT_INFINITE)
        os._exit(PARENT_GONE_EXIT_CODE)

    threading.Thread(target=wait_for_parent, name="parent-death", daemon=True).start()


def peak_rss(pid=None):
    return status_bytes(pid or os.getpid(), "VmHWM")


def step_memory(gpu):
    ram = status_bytes(os.getpid(), "VmRSS") or None
    vram = None
    if gpu:
        try:
            vram = gpu_resident_bytes().get(os.getpid())
        except (OSError, subprocess.SubprocessError):
            pass
        torch = sys.modules.get("torch")
        cuda = getattr(torch, "cuda", None)
        if cuda and getattr(cuda, "is_initialized", lambda: False)():
            reserved = cuda.max_memory_reserved()
            vram = max(vram or 0, reserved)
    return ram, vram


class PeakSampler:
    """Sample injected numeric fields at boundaries and on one joined polling thread."""

    def __init__(self, probe, interval=0.1, poll_probe=None):
        self.probe, self.poll_probe, self.interval = probe, poll_probe or probe, interval
        self.peaks = []
        self.stopped = threading.Event()
        self.thread = None

    def sample(self, probe):
        values = probe()
        if not self.peaks:
            self.peaks = [None] * len(values)
        for index, value in enumerate(values):
            if value is not None:
                self.peaks[index] = max(self.peaks[index] or 0, value)

    def poll(self):
        while not self.stopped.wait(self.interval):
            self.sample(self.poll_probe)

    def __enter__(self):
        self.sample(self.probe)
        if self.interval is not None:
            self.thread = threading.Thread(target=self.poll)
            self.thread.start()
        return self

    def __exit__(self, *_):
        self.stopped.set()
        if self.thread is not None:
            self.thread.join()
        self.sample(self.probe)


class NullRecorder:
    def step(self, *args, **kwargs):
        return contextlib.nullcontext({})


NULL_RECORDER = NullRecorder()


class StepRecorder:
    """Wall time and process RSS peaks; GPU boundaries also include torch's reserved peak. A name is
    recorded once, unless each entry passes `summed` (a step run once per part): its entries then add
    into one row, triangles and time summed, the largest peaks kept."""

    def __init__(self, clock=time.monotonic, probe=step_memory, interval=0.1):
        self.clock, self.probe, self.interval = clock, probe, interval
        self.rows, self.summed = [], set()

    @contextlib.contextmanager
    def step(self, name, triangles_in, gpu=False, summed=False):
        earlier = next((row for row in self.rows if row["step"] == name), None)
        if earlier is not None and not (summed and name in self.summed):
            raise ValueError(f"repeated step: {name}")
        row = {"step": name, "triangles_in": triangles_in, "triangles_out": triangles_in,
               "wall_s": 0.0, "peak_ram_bytes": None, "peak_vram_bytes": None}
        if earlier is None:
            self.rows.append(row)
            if summed:
                self.summed.add(name)
        torch = sys.modules.get("torch")
        cuda = getattr(torch, "cuda", None)
        if gpu and cuda and getattr(cuda, "is_initialized", lambda: False)():
            cuda.reset_peak_memory_stats()
        poll_probe = lambda: self.probe(False)
        sampler = PeakSampler(lambda: self.probe(gpu), self.interval, poll_probe)
        try:
            with sampler:
                started = self.clock()
                try:
                    yield row
                finally:
                    row["wall_s"] = self.clock() - started
        finally:
            row["peak_ram_bytes"], row["peak_vram_bytes"] = sampler.peaks
            if earlier is not None:
                for key in ("triangles_in", "triangles_out", "wall_s"):
                    earlier[key] += row[key]
                for key in ("peak_ram_bytes", "peak_vram_bytes"):
                    earlier[key] = max((v for v in (earlier[key], row[key]) if v is not None), default=None)


def function_name(function):
    while isinstance(function, functools.partial):
        function = function.func
    return getattr(function, '__name__', type(function).__name__)


def _task(connection, function, args, estimates=FIT_BYTES, parent_pid=None):
    global _task_reservation
    parent_death_signal(parent_pid if parent_pid is not None else os.getppid())
    if hasattr(os, "setsid"):
        os.setsid()
    _task_reservation = estimates
    started = time.monotonic()
    try:
        connection.send((True, function(*args)))
    except BaseException:
        detail = traceback.format_exc()
        print(detail, flush=True)
        connection.send((False, detail))
    finally:
        torch = sys.modules.get("torch")
        device = torch.cuda.max_memory_reserved() if torch and torch.cuda.is_initialized() else 0
        name = function_name(function) + ":" + ",".join(str(arg) for arg in args if isinstance(arg, pathlib.Path))
        print(f"worker {name} pid={os.getpid()} wall_s={time.monotonic() - started:.3f} "
              f"peak_rss_bytes={peak_rss()} "
              f"peak_gpu_reserved_bytes={device}", flush=True)
        connection.close()


class TaskExecutor:
    """Spawn tasks independently, admitting their remaining allocations against live memory."""
    def __init__(self):
        self.pending = []
        self.queue = deque()
        self.priority_queue = deque()
        self.active = []
        self.condition = threading.Condition(threading.RLock())
        self.closed = False
        self.failure = None
        self.context = multiprocessing.get_context("spawn")
        self.thread = threading.Thread(target=self._run)
        self.previous_sigterm = None
        if threading.current_thread() is threading.main_thread():
            self.previous_sigterm = signal.signal(signal.SIGTERM, self._sigterm)
        self.thread.start()

    def submit(self, function, *args, estimates=FIT_BYTES, priority=False):
        future = concurrent.futures.Future()
        with self.condition:
            if self.closed or self.failure:
                raise RuntimeError("executor is closed or failed") from self.failure
            self.pending.append(future)
            item = (future, function, args, estimates)
            (self.priority_queue if priority else self.queue).append(item)
            self.condition.notify_all()
        return future

    def _run(self):
        try:
            self._schedule()
        except BaseException as error:
            with self.condition:
                self.failure = error
                for future in list(self.pending):
                    if not future.done():
                        future.set_exception(error)
                self.queue.clear()
                self.priority_queue.clear()
                self.pending.clear()
        finally:
            with self.condition:
                for process, connection, future, estimates in self.active:
                    if self.failure:
                        self._kill(process)
                    process.join()
                    connection.close()
                    process.close()
                self.active.clear()

    @staticmethod
    def _kill(process):
        if hasattr(os, "killpg"):
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        if process.is_alive():
            process.kill()

    def _sigterm(self, number, frame):
        with self.condition:
            for process, *_ in self.active:
                self._kill(process)
        raise SystemExit(128 + number)

    def _schedule(self):
        next_query = 0
        query_failures = QueryFailures()
        last_wait_log = None
        while True:
            with self.condition:
                if self.failure:
                    raise self.failure
                for item in list(self.active):
                    process, connection, future, estimates = item
                    if connection.poll():
                        try:
                            success, result = connection.recv()
                        except EOFError:
                            success, result = False, f"worker {process.pid} exited without a result"
                        process.join()
                        self.active.remove(item)
                        connection.close()
                        process.close()
                        if not success:
                            raise RuntimeError(result)
                        future.set_result(result)
                        self.pending.remove(future)
                    elif not process.is_alive():
                        if connection.poll():
                            continue
                        raise RuntimeError(f"worker {process.pid} exited with code {process.exitcode}")
                if self.closed and not self.queue and not self.priority_queue and not self.active:
                    return
                if (self.queue or self.priority_queue) and time.monotonic() >= next_query:
                    query_error = None
                    self.condition.release()
                    try:
                        free = available_bytes(gpu=True)
                        gpu = gpu_resident_bytes()
                    except FileNotFoundError:
                        raise
                    except (subprocess.TimeoutExpired, OSError, subprocess.CalledProcessError) as error:
                        query_error = error
                    finally:
                        self.condition.acquire()
                    if self.failure:
                        raise self.failure
                    now = time.monotonic()
                    next_query = now + 2
                    if query_error is not None:
                        expired, warn = query_failures.failed(now)
                        if expired:
                            raise RuntimeError(f"memory queries failed for {GPU_QUERY_FAILURE_SECONDS} "
                                               "seconds of consecutive failures; worker admission unavailable") from query_error
                        if warn:
                            print(f"memory query failed: {query_error}; worker admission paused, retrying", flush=True)
                        self.condition.wait(timeout=0.1)
                        continue
                    query_failures.recovered()
                    free = projected_available(free, [(estimates, resident_bytes(process.pid, gpu))
                                               for process, _, _, estimates in self.active])
                    for queued in [*self.priority_queue, *self.queue]:
                        if len(self.active) >= cores_available():
                            break
                        future, function, args, estimates = queued
                        priority = queued in self.priority_queue
                        if not worker_capacity(free, estimates if self.active else (0,) * 3, FLOORS, 1):
                            continue
                        (self.priority_queue if priority else self.queue).remove(queued)
                        print(f"admit {function_name(function)} projected_available={free} reservation={estimates}", flush=True)
                        receive, send = self.context.Pipe(duplex=False)
                        process = self.context.Process(target=_task, args=(send, function, args, estimates, os.getpid()))
                        try:
                            process.start()
                        except BaseException:
                            receive.close()
                            send.close()
                            raise
                        send.close()
                        self.active.append((process, receive, future, estimates))
                        free = projected_available(free, [(estimates, (0,) * 3)])
                    if (self.queue or self.priority_queue) and not self.active:
                        raise RuntimeError(f"worker memory admission failed: available={free}, "
                                           f"required={[item[3] for item in [*self.priority_queue, *self.queue]]}, floors={FLOORS}")
                    if (self.queue or self.priority_queue) and last_wait_log is None:
                        last_wait_log = time.monotonic()
                    if (self.queue or self.priority_queue) and time.monotonic() - last_wait_log >= 10:
                        print(f"admission wait projected_available={free} queued={len(self.queue) + len(self.priority_queue)} "
                              f"active={len(self.active)}", flush=True)
                        last_wait_log = time.monotonic()
                if not self.queue and not self.priority_queue:
                    last_wait_log = None
                self.condition.wait(timeout=0.1)

    def __enter__(self):
        return self

    def __exit__(self, *error):
        with self.condition:
            self.closed = True
            if error[0]:
                self.failure = error[1]
                for future, *_ in [*self.priority_queue, *self.queue]:
                    future.cancel()
                self.queue.clear()
                self.priority_queue.clear()
            self.condition.notify_all()
        self.thread.join()
        if self.previous_sigterm is not None:
            signal.signal(signal.SIGTERM, self.previous_sigterm)
        if self.failure and not error[0]:
            raise self.failure
