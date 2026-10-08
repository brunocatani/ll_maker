"""Identify the MO2 launch context, without selecting another running instance."""
import ctypes
from ctypes import wintypes
import os
from pathlib import Path


def injected_module():
    if os.name != 'nt':
        return None
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    kernel.GetModuleHandleW.restype = wintypes.HMODULE
    kernel.GetModuleFileNameW.argtypes = [wintypes.HMODULE, wintypes.LPWSTR, wintypes.DWORD]
    kernel.GetModuleFileNameW.restype = wintypes.DWORD
    handle = kernel.GetModuleHandleW('usvfs_x64.dll')
    if not handle:
        return None
    buffer = ctypes.create_unicode_buffer(32768)
    length = kernel.GetModuleFileNameW(handle, buffer, len(buffer))
    if not length or length >= len(buffer):
        raise OSError('Cannot read the injected MO2 library path')
    return Path(buffer.value)


def launching_organizer():
    """Walk this process's ancestors, not the list of unrelated MO2 windows."""
    if os.name != 'nt':
        return None
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    class Entry(ctypes.Structure):
        _fields_ = [('dwSize', wintypes.DWORD), ('cntUsage', wintypes.DWORD),
                    ('pid', wintypes.DWORD), ('heap', ctypes.c_size_t),
                    ('module', wintypes.DWORD), ('threads', wintypes.DWORD),
                    ('parent', wintypes.DWORD), ('priority', wintypes.LONG),
                    ('flags', wintypes.DWORD), ('name', wintypes.WCHAR * 260)]
    kernel.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(Entry)]
    kernel.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(Entry)]
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    snapshot = kernel.CreateToolhelp32Snapshot(2, 0)
    if snapshot == ctypes.c_void_p(-1).value:
        raise OSError('Cannot inspect the MO2 launch process')
    processes = {}
    try:
        entry = Entry()
        entry.dwSize = ctypes.sizeof(entry)
        available = kernel.Process32FirstW(snapshot, ctypes.byref(entry))
        while available:
            processes[entry.pid] = (entry.parent, entry.name)
            available = kernel.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        kernel.CloseHandle(snapshot)
    pid, visited = os.getpid(), set()
    while pid in processes and pid not in visited:
        visited.add(pid)
        parent, name = processes[pid]
        if name.lower() == 'modorganizer.exe':
            handle = kernel.OpenProcess(0x1000, False, pid)
            if not handle:
                raise OSError('Cannot read the launching MO2 process path')
            try:
                buffer = ctypes.create_unicode_buffer(32768)
                length = wintypes.DWORD(len(buffer))
                if not kernel.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(length)):
                    raise OSError('Cannot identify the launching MO2 executable')
                return Path(buffer.value)
            finally:
                kernel.CloseHandle(handle)
        pid = parent
    return None


def detect_instance():
    module = injected_module()
    if module is None:
        raise ValueError('Launch LL Maker from Mod Organizer 2.')
    organizer = launching_organizer()
    if organizer is not None:
        root = organizer.parent
        if (root / 'ModOrganizer.ini').is_file():
            return str(root)
        raise ValueError(f'MO2 launched LL Maker, but its instance configuration was not found beside {organizer}.')
    # MO2 helper launches can outlive their parent. The injected library remains
    # evidence of the actual launch instance; never guess from running windows.
    for root in (module.parent, module.parent.parent):
        if (root / 'ModOrganizer.ini').is_file():
            return str(root)
    raise ValueError('The injected MO2 instance configuration could not be located.')
