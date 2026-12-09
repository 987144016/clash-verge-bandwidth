"""Find the official Clash process and observe its Windows process lifetime."""

import ctypes
from ctypes import wintypes
import os
from pathlib import Path


_kernel = ctypes.WinDLL('kernel32', use_last_error=True)
_kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
_kernel.OpenProcess.restype = wintypes.HANDLE
_kernel.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD,
                                              wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
_kernel.QueryFullProcessImageNameW.restype = wintypes.BOOL
_kernel.CloseHandle.argtypes = [wintypes.HANDLE]
_kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
_kernel.WaitForSingleObject.restype = wintypes.DWORD
_kernel.ProcessIdToSessionId.argtypes = [wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
_kernel.ProcessIdToSessionId.restype = wintypes.BOOL
_kernel.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
_kernel.CreateToolhelp32Snapshot.restype = wintypes.HANDLE

_QUERY_IMAGE = 0x1000
_SYNCHRONIZE = 0x00100000
_WAIT_TIMEOUT = 258
_SNAPSHOT_PROCESSES = 2
_INVALID_HANDLE = ctypes.c_void_p(-1).value


class _ProcessEntry(ctypes.Structure):
    _fields_ = [
        ('size', wintypes.DWORD), ('usage', wintypes.DWORD), ('pid', wintypes.DWORD),
        ('heap', ctypes.c_size_t), ('module', wintypes.DWORD), ('threads', wintypes.DWORD),
        ('parent', wintypes.DWORD), ('priority', wintypes.LONG), ('flags', wintypes.DWORD),
        ('executable', wintypes.WCHAR * 260),
    ]


for _enumerate in (_kernel.Process32FirstW, _kernel.Process32NextW):
    _enumerate.argtypes = [wintypes.HANDLE, ctypes.POINTER(_ProcessEntry)]
    _enumerate.restype = wintypes.BOOL

def official_executables():
    roots = (os.getenv('ProgramFiles'), os.getenv('ProgramW6432'), os.getenv('LOCALAPPDATA'))
    return tuple(dict.fromkeys(
        parent / 'Clash Verge' / 'clash-verge.exe'
        for root in filter(None, roots)
        for parent in (Path(root), Path(root) / 'Programs')
    ))


_allowed = {os.path.normcase(str(path)) for path in official_executables()}


def _session_id(pid):
    session = wintypes.DWORD()
    if _kernel.ProcessIdToSessionId(pid, ctypes.byref(session)):
        return session.value
    return None


def _official_image(handle):
    size = wintypes.DWORD(32768)
    name = ctypes.create_unicode_buffer(size.value)
    return (bool(_kernel.QueryFullProcessImageNameW(handle, 0, name, ctypes.byref(size)))
            and os.path.normcase(name.value) in _allowed)


def is_clash_process(pid):
    handle = _kernel.OpenProcess(_QUERY_IMAGE, False, pid)
    if not handle:
        return False
    try:
        return _official_image(handle)
    finally:
        _kernel.CloseHandle(handle)


class ProcessLifetime:
    def __init__(self, pid, handle):
        self.pid = pid
        self.handle = handle

    @classmethod
    def open(cls, pid):
        handle = _kernel.OpenProcess(_QUERY_IMAGE | _SYNCHRONIZE, False, pid)
        return cls(pid, handle) if handle else None

    def finished(self, milliseconds=0):
        return _kernel.WaitForSingleObject(self.handle, milliseconds) != _WAIT_TIMEOUT

    def __enter__(self):
        return self

    def __exit__(self, *_):
        _kernel.CloseHandle(self.handle)


def find_clash_owner():
    session = _session_id(os.getpid())
    if session is None:
        return None
    snapshot = _kernel.CreateToolhelp32Snapshot(_SNAPSHOT_PROCESSES, 0)
    if not snapshot or snapshot == _INVALID_HANDLE:
        return None
    try:
        entry = _ProcessEntry()
        entry.size = ctypes.sizeof(entry)
        more = _kernel.Process32FirstW(snapshot, ctypes.byref(entry))
        while more:
            if entry.executable.casefold() == 'clash-verge.exe' and _session_id(entry.pid) == session:
                owner = ProcessLifetime.open(entry.pid)
                if owner is not None:
                    if _official_image(owner.handle) and not owner.finished():
                        return owner
                    _kernel.CloseHandle(owner.handle)
            more = _kernel.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        _kernel.CloseHandle(snapshot)
    return None


def watch_owner(owner, quit_requested, on_exit):
    while not quit_requested.is_set():
        if owner.finished(250):
            if not quit_requested.is_set():
                on_exit()
            return
