"""Local Windows resource probes and read sharing for large immutable assets."""
import ctypes
from contextlib import contextmanager


@contextmanager
def readonly(path):
    """Allow other readers, deny writes and replacement until the handle closes."""
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    open_file = kernel.CreateFileW
    open_file.argtypes = (ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p,
                          ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p)
    open_file.restype = ctypes.c_void_p
    # GENERIC_READ, FILE_SHARE_READ, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL
    handle = open_file(str(path), 0x80000000, 1, None, 3, 0x80, None)
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        yield path
    finally:
        kernel.CloseHandle(ctypes.c_void_p(handle))


class MemoryStatus(ctypes.Structure):
    _fields_ = [("size", ctypes.c_uint32), ("load", ctypes.c_uint32)] + [
        (k, ctypes.c_uint64) for k in ("total", "free", "limit", "commit_free", "virtual", "vfree", "ext")
    ]


def memory():
    status = MemoryStatus()
    status.size = ctypes.sizeof(status)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        raise ctypes.WinError()
    return status.free, status.commit_free
