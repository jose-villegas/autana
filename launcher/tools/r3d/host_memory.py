"""Read Windows physical memory and commit headroom for host admission."""
import ctypes


class _MemoryStatus(ctypes.Structure):
    _fields_ = [("length", ctypes.c_uint32), ("load", ctypes.c_uint32)] + [
        (name, ctypes.c_uint64) for name in (
            "total_physical", "available_physical", "commit_limit", "available_commit",
            "total_virtual", "available_virtual", "available_extended_virtual")
    ]


def windows_memory():
    """Available physical bytes and bytes the current process can still commit."""
    status = _MemoryStatus(length=ctypes.sizeof(_MemoryStatus))
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    if not kernel.GlobalMemoryStatusEx(ctypes.byref(status)):
        raise ctypes.WinError(ctypes.get_last_error())
    return status.available_physical, status.available_commit
