"""Which process a server of the local notebook is, so that nothing else is stopped in its place: Windows gives the PID of
a process that has ended to another one. A process is told by its PID, its program and the time of its start together.

For Windows. Only the standard library: the notebook's kernel, another Python than the app's, imports it."""
import contextlib
import ctypes
import functools
import subprocess
from ctypes import wintypes

STOP_WAIT = 30      # seconds that a process gets to end after it was stopped

_QUERY, _SYNCHRONIZE, _TERMINATE = 0x1000, 0x00100000, 0x0001     # access rights
_STILL_RUNS = 0x102     # WAIT_TIMEOUT
_ALL_PROCESSES, _TOO_SMALL = 5, 0xC0000004      # SystemProcessInformation, STATUS_INFO_LENGTH_MISMATCH


class _ProcessEntry(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("usage", wintypes.DWORD), ("pid", wintypes.DWORD), ("heap", ctypes.c_size_t),
                ("module", wintypes.DWORD), ("threads", wintypes.DWORD), ("parent", wintypes.DWORD),
                ("priority", wintypes.LONG), ("flags", wintypes.DWORD), ("name", wintypes.WCHAR * 260)]


class _SystemProcess(ctypes.Structure):
    """The start of SYSTEM_PROCESS_INFORMATION; `next` is the distance to the next one, 0 in the last."""
    _fields_ = [("next", wintypes.ULONG), ("threads", wintypes.ULONG), ("counts", ctypes.c_ulonglong * 3),
                ("created", ctypes.c_ulonglong), ("times", ctypes.c_ulonglong * 2), ("name_length", wintypes.ULONG),
                ("name", ctypes.c_void_p), ("priority", wintypes.LONG), ("pid", ctypes.c_size_t)]


@functools.lru_cache(maxsize=None)
def _windows():
    api = ctypes.WinDLL("kernel32", use_last_error=True)
    for name, result, *arguments in (
            ("OpenProcess", wintypes.HANDLE, wintypes.DWORD, wintypes.BOOL, wintypes.DWORD),
            ("CloseHandle", wintypes.BOOL, wintypes.HANDLE),
            ("WaitForSingleObject", wintypes.DWORD, wintypes.HANDLE, wintypes.DWORD),
            ("TerminateProcess", wintypes.BOOL, wintypes.HANDLE, wintypes.UINT),
            ("GetProcessTimes", wintypes.BOOL, wintypes.HANDLE, *[ctypes.POINTER(ctypes.c_ulonglong)] * 4),
            ("QueryFullProcessImageNameW", wintypes.BOOL, wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
             ctypes.POINTER(wintypes.DWORD)),
            ("CreateToolhelp32Snapshot", wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD),
            ("Process32FirstW", wintypes.BOOL, wintypes.HANDLE, ctypes.POINTER(_ProcessEntry)),
            ("Process32NextW", wintypes.BOOL, wintypes.HANDLE, ctypes.POINTER(_ProcessEntry))):
        function = getattr(api, name)
        function.restype, function.argtypes = result, arguments
    return api


@contextlib.contextmanager
def _opened(pid, rights):
    """A handle of the process, None when there is none or Windows refuses it. While it is open nothing else gets the PID."""
    handle = _windows().OpenProcess(rights, False, pid)
    try:
        yield handle
    finally:
        if handle:
            _windows().CloseHandle(handle)


def _runs(handle):
    return _windows().WaitForSingleObject(handle, 0) == _STILL_RUNS


def _created(handle):
    times = [ctypes.c_ulonglong() for _ in range(4)]
    return times[0].value if _windows().GetProcessTimes(handle, *map(ctypes.byref, times)) else None


def _created_unopened(pid):
    """_created of a process that Windows does not let us open; None when none has the PID or Windows does not say."""
    query, needed = ctypes.WinDLL("ntdll").NtQuerySystemInformation, wintypes.ULONG(0)
    query.restype, query.argtypes = wintypes.ULONG, [wintypes.ULONG, ctypes.c_void_p, wintypes.ULONG, ctypes.POINTER(wintypes.ULONG)]
    status = _TOO_SMALL
    while status == _TOO_SMALL:
        found = ctypes.create_string_buffer(needed.value + 65536)       # others may start between two calls
        status = query(_ALL_PROCESSES, found, len(found), ctypes.byref(needed))
    if status:
        return None
    at = 0
    while (process := _SystemProcess.from_buffer(found, at)).pid != pid:
        if not process.next:
            return None
        at += process.next
    return process.created


def _identity(pid, handle):
    if not handle or not _runs(handle):
        return None
    path, length = ctypes.create_unicode_buffer(32768), wintypes.DWORD(32768)
    if not _windows().QueryFullProcessImageNameW(handle, 0, path, ctypes.byref(length)):
        return None
    return {"pid": pid, "path": path.value, "created": _created(handle)}


def identity(pid: int) -> dict | None:
    """{"pid", "path": its program, "created": the time of its start} of a running process; None when none has the PID or
    Windows does not say."""
    with _opened(pid, _QUERY | _SYNCHRONIZE) as handle:
        return _identity(pid, handle)


def runs(record: dict) -> bool:
    """Whether the process of `record` (identity) still runs."""
    return identity(record["pid"]) == _process_of(record)


def _process_of(record):
    return {key: record[key] for key in ("pid", "path", "created")}


def stop(record: dict) -> bool:
    """Stop the process of `record` (identity) with all that it started. False, and nothing is stopped, when it does not
    run any more, whatever has its PID now. Raises PermissionError when Windows does not allow it or one of them does not
    end."""
    pid = record["pid"]
    with _opened(pid, _QUERY | _SYNCHRONIZE | _TERMINATE) as handle:
        if handle:
            if _identity(pid, handle) != _process_of(record):
                return False
            _end(pid, handle)
            return True
    if not runs(record):
        return False
    raise PermissionError(f"Windows does not allow it to stop PID {pid} ({record['path']}): it was probably started as "
                          "administrator. End it in Task Manager.")


def _end(pid, handle):
    """Stop the process of this handle and all below it. All handles stay open until the end: with one process others can
    end (the python.exe of a venv takes the one that it started with it), and only its PID tells whose children are left."""
    tree, refused = {pid: handle}, {}
    with contextlib.ExitStack() as opened:
        while True:
            while new := _children(tree, opened, refused):
                tree.update(new)
            for of_process in tree.values():
                _windows().TerminateProcess(of_process, 1)
            for each, of_process in tree.items():
                if _windows().WaitForSingleObject(of_process, STOP_WAIT * 1000) == _STILL_RUNS:
                    raise PermissionError(f"PID {each} did not end in {STOP_WAIT} seconds. Run this cell again.")
            if not _children(tree, opened, refused):     # one that was started meanwhile
                break
    running = {each for each, _, _ in processes()}
    if left := [f"PID {child} ({name})" for child, name in refused.items() if child in running]:
        raise PermissionError(f"Windows does not allow it to end {', '.join(left)}, which PID {pid} started: it was "
                              "probably started as administrator. End it in Task Manager.")


def _children(tree, opened, refused):
    """{PID: handle} of the processes that those of `tree` started and that are not in it. Those that Windows does not
    allow to end go into `refused` as {PID: name of its program}."""
    found = {}
    for child, parent, name in processes():
        if parent in tree and child not in tree:
            handle = opened.enter_context(_opened(child, _QUERY | _SYNCHRONIZE | _TERMINATE))
            # One that is older belongs to a process that had this PID before.
            if handle:
                if _created(handle) >= _created(tree[parent]):
                    found[child] = handle
            elif (created := _created_unopened(child)) is None or created >= _created(tree[parent]):
                refused[child] = name
    return found


def processes() -> list[tuple[int, int, str]]:
    """(PID, PID of the process that started it, name of its program) of every process."""
    snapshot, entry, found = _windows().CreateToolhelp32Snapshot(2, 0), _ProcessEntry(), []
    entry.size = ctypes.sizeof(entry)
    try:
        more = _windows().Process32FirstW(snapshot, ctypes.byref(entry))
        while more:
            found.append((entry.pid, entry.parent, entry.name))
            more = _windows().Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        _windows().CloseHandle(snapshot)
    return found


def listeners() -> dict[int, int]:
    """{port: the PID of the process that listens on it}."""
    reply = subprocess.run(["netstat", "-ano", "-p", "TCP"], capture_output=True, text=True, errors="replace",
                           creationflags=subprocess.CREATE_NO_WINDOW).stdout
    # Its words are those of the language of Windows; only a listening socket has the foreign port 0.
    rows = [row for line in reply.splitlines() if len(row := line.split()) == 5 and row[0] == "TCP" and row[2].endswith(":0")]
    return {int(row[1].rpartition(":")[2]): int(row[4]) for row in rows}
