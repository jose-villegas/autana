"""Start and stop commands as one process tree, so children holding pipes or locks die with them."""
import contextlib
import multiprocessing
import os
import queue
import signal
import subprocess
import sys
import threading
import time

JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
JOB_OBJECT_LIMIT_BREAKAWAY_OK = 0x800
JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
CREATE_SUSPENDED = 0x4
PR_SET_PDEATHSIG = 1
WATCH_SECONDS = 0.5
STOP_SECONDS = 10
READER_SECONDS = 2
# Exit status of a Windows worker whose parent is gone: Linux's SIGKILL has no Windows counterpart.
_PARENT_GONE_EXIT_CODE = 1

# The environment variable naming the file a stage's guard (local_schedule.guard_stage) times progress by; a
# tool under the guard calls progressed() each time a task or bake finishes.
STAGE_PROGRESS_ENV = "AUTANA_STAGE_PROGRESS"


def progressed():
    """Tell the stage's guard, when one runs this, that a task finished; a guard's lost file never fails the work."""
    path = os.environ.get(STAGE_PROGRESS_ENV)
    if path:
        try:
            with open(path, "a"):
                os.utime(path)
        except OSError:
            pass


def install_console_interrupt_handler():
    """Windows Ctrl-Break must unwind locks and ports through KeyboardInterrupt."""
    if os.name == "nt":
        signal.signal(signal.SIGBREAK, signal.default_int_handler)


@contextlib.contextmanager
def terminate_unwinds():
    """Inside, SIGTERM raises KeyboardInterrupt, so finally blocks still stop
    child trees and release locks. Main thread only, and only while nothing
    else handles SIGTERM."""
    handle = (threading.current_thread() is threading.main_thread()
              and signal.getsignal(signal.SIGTERM) == signal.SIG_DFL)
    if handle:
        signal.signal(signal.SIGTERM, signal.default_int_handler)
    try:
        yield
    finally:
        if handle:
            signal.signal(signal.SIGTERM, signal.SIG_DFL)


def windows_job_binding(kernel=None):
    import ctypes
    from ctypes import wintypes
    kernel = kernel or ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateJobObjectW.restype = wintypes.HANDLE
    kernel.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    kernel.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    kernel.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    return kernel


def create_kill_on_close_job(breakaway_ok=False, kernel=None):
    """Create a Windows job, or return None when ownership is unavailable."""
    import ctypes
    from ctypes import wintypes
    class BasicLimits(ctypes.Structure):
        _fields_ = [("process_time", ctypes.c_int64), ("job_time", ctypes.c_int64),
                    ("flags", wintypes.DWORD), ("minimum", ctypes.c_size_t),
                    ("maximum", ctypes.c_size_t), ("active", wintypes.DWORD),
                    ("affinity", ctypes.c_size_t), ("priority", wintypes.DWORD),
                    ("scheduling", wintypes.DWORD)]

    class ExtendedLimits(ctypes.Structure):
        _fields_ = [("basic", BasicLimits), ("io", ctypes.c_uint64 * 6),
                    ("process_memory", ctypes.c_size_t), ("job_memory", ctypes.c_size_t),
                    ("peak_process", ctypes.c_size_t), ("peak_job", ctypes.c_size_t)]

    kernel = windows_job_binding(kernel)
    job = kernel.CreateJobObjectW(None, None)
    if job:
        limits = ExtendedLimits()
        limits.basic.flags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if breakaway_ok:
            limits.basic.flags |= JOB_OBJECT_LIMIT_BREAKAWAY_OK
        if kernel.SetInformationJobObject(job, JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
                                          ctypes.byref(limits), ctypes.sizeof(limits)):
            return job
        kernel.CloseHandle(job)
    return None


def bind_parent_lifetime(parent_pid):
    """Linux: SIGKILL this child when its parent dies, even by SIGKILL.
    If the parent is already gone when prctl runs, no signal comes, so the
    child kills itself. The signal follows the thread that started the child:
    start it from the thread that waits for it."""
    import ctypes
    prctl = ctypes.CDLL(None, use_errno=True).prctl

    def bind():
        if prctl(PR_SET_PDEATHSIG, signal.SIGKILL, 0, 0, 0) != 0:
            raise OSError(ctypes.get_errno(), "cannot bind child to parent lifetime")
        if os.getppid() != parent_pid:
            os.kill(os.getpid(), signal.SIGKILL)

    return bind


def end_with_parent(parent_pid=None):
    """End this multiprocessing worker the moment its parent dies, even by SIGKILL or TerminateProcess.

    Linux arms PR_SET_PDEATHSIG (bind_parent_lifetime) against `parent_pid`, by default the
    current parent. Windows has no such flag: a daemon thread joins the parent's sentinel, which
    spawn opened while the parent was alive, so a reused process id cannot stand in for it."""
    if sys.platform.startswith("linux"):
        bind_parent_lifetime(os.getppid() if parent_pid is None else parent_pid)()
    elif os.name == "nt":
        parent = multiprocessing.parent_process()
        if parent is not None:
            threading.Thread(target=_exit_after, args=(parent,), name="parent-death", daemon=True).start()


def _exit_after(parent):
    parent.join()
    os._exit(_PARENT_GONE_EXIT_CODE)


ERROR_ACCESS_DENIED = 5
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
STILL_ACTIVE = 259


def windows_kernel32():
    """kernel32 with the calls the process table and job code share typed:
    an untyped HANDLE is truncated to 32 bits on a 64-bit build."""
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    return kernel32


def windows_process_alive(pid, kernel32=None):
    """Never os.kill(pid, 0) on Windows: signal 0 there is CTRL_C_EVENT, so
    CPython calls GenerateConsoleCtrlEvent and treats the pid as a console
    process group. For a process on another console that fails with
    ERROR_INVALID_PARAMETER: a live holder reads as dead and its lock is
    taken, and for one sharing the caller's console it delivers Ctrl+C.
    Asks the process table instead: a pid that cannot be opened for any
    reason but access denied is gone, and an opened one is alive until it
    reports an exit code."""
    import ctypes
    from ctypes import wintypes

    if kernel32 is None:
        kernel32 = windows_kernel32()
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return ctypes.get_last_error() == ERROR_ACCESS_DENIED
    try:
        code = wintypes.DWORD()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return True
        return code.value == STILL_ACTIVE
    finally:
        kernel32.CloseHandle(handle)



def launch_process_tree(command, *, parent_lifetime=False, new_session=True, **options):
    """Start command as one stoppable tree: a new session on POSIX, a job assigned before it runs on Windows."""
    if os.name != "nt":
        options["start_new_session"] = new_session
        if parent_lifetime and sys.platform.startswith("linux"):
            parent_pid = os.getpid()
            options["preexec_fn"] = bind_parent_lifetime(parent_pid)
        return subprocess.Popen(command, **options)
    import ctypes
    from ctypes import wintypes
    kernel = windows_job_binding()
    job = create_kill_on_close_job(kernel=kernel)
    if not job:
        print("process tree: could not create a job object; using tree kill", file=sys.stderr)
        return subprocess.Popen(command, **options)
    process = None
    try:
        options["creationflags"] = options.get("creationflags", 0) | CREATE_SUSPENDED
        process = subprocess.Popen(command, **options)
        if kernel.AssignProcessToJobObject(job, int(process._handle)):
            process._tree_job = job
        else:
            kernel.CloseHandle(job)
            job = None
            print("process tree: could not assign a job object; using tree kill", file=sys.stderr)
        # Popen closes the thread handle, so _handle and NtResumeProcess are used instead of ResumeThread.
        resume = ctypes.WinDLL("ntdll").NtResumeProcess
        resume.argtypes = [wintypes.HANDLE]
        if resume(int(process._handle)) < 0:
            raise OSError("cannot resume capture process")
        return process
    except BaseException:
        if process is not None:
            process.kill()
            process.wait()
        if job:
            kernel.CloseHandle(job)
            if process is not None:
                process._tree_job = None
        raise


def close_process_tree(process):
    """Close the Windows job, killing any descendant still in it; a no-op on POSIX."""
    job = getattr(process, "_tree_job", None)
    if os.name == "nt" and job:
        import ctypes
        from ctypes import wintypes
        close = ctypes.WinDLL("kernel32").CloseHandle
        close.argtypes = [wintypes.HANDLE]
        close(job)
        process._tree_job = None


def terminate_tree(process):
    """Escalate POSIX termination; on Windows close the job, or taskkill the tree when no job was assigned."""
    if os.name == "nt":
        if getattr(process, "_tree_job", None):
            close_process_tree(process)
        else:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(process.pid)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10)
        return
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    try:
        process.wait(timeout=2)
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def stop_process_tree(process):
    """Stop a tree started by launch_process_tree, then release its job."""
    terminate_tree(process)
    try:
        process.wait(timeout=STOP_SECONDS)
    except subprocess.TimeoutExpired:
        pass
    finally:
        close_process_tree(process)


def run_process_tree(command, timeout=None, *, watch=None, on_line=None, **options):
    """Run command as one tree to its end, as subprocess.run does without check. Past `timeout` seconds it
    raises TimeoutExpired carrying the output so far; `watch`, called at least every WATCH_SECONDS, stops the
    run by raising; `on_line` takes each line of stdout and stderr together, as text, in this thread as it comes.
    Any exception stops the whole tree first, a stop's own timeout never hiding it; the job is always closed."""
    if on_line:
        if {"stdout", "stderr"} & options.keys() or options.get("stdin") == subprocess.PIPE:
            raise ValueError("on_line reads stdout and stderr itself and writes no stdin")
        options.update(stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
    deadline = None if timeout is None else time.monotonic() + timeout
    process = launch_process_tree(command, **options)
    output = errors = lines = reader = None
    if on_line:
        lines = queue.Queue()

        def read():
            try:
                for line in process.stdout:
                    lines.put(line)
                lines.put(None)
            except BaseException as error:  # an undecodable line fails the run in the caller's thread
                lines.put(error)
        reader = threading.Thread(target=read, daemon=True)
        reader.start()
    try:
        while True:
            if watch:
                watch()
            step = WATCH_SECONDS
            if deadline is not None:
                if deadline <= time.monotonic():
                    raise subprocess.TimeoutExpired(command, timeout)
                step = min(step, deadline - time.monotonic())
            if lines is None:
                with contextlib.suppress(subprocess.TimeoutExpired):
                    output, errors = process.communicate(timeout=step)
                    break
                continue
            try:
                line = lines.get(timeout=step)
            except queue.Empty:
                continue
            if isinstance(line, BaseException):
                raise line
            if line is not None:
                on_line(line)
                continue
            lines.put(None)  # the end stays seen should the wait time out
            with contextlib.suppress(subprocess.TimeoutExpired):
                process.wait(step)
                break
    except BaseException as error:
        with contextlib.suppress(subprocess.TimeoutExpired):
            stop_process_tree(process)
        if lines is None:  # drain and close the pipes, unless a holder escaped the tree
            with contextlib.suppress(subprocess.TimeoutExpired):
                drained = process.communicate(timeout=READER_SECONDS)
                if isinstance(error, subprocess.TimeoutExpired):
                    error.output, error.stderr = drained
        raise
    finally:
        close_process_tree(process)
        if reader:
            reader.join(timeout=READER_SECONDS)
            if not reader.is_alive():
                process.stdout.close()
    return subprocess.CompletedProcess(command, process.returncode, output, errors)
