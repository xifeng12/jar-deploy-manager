"""Notify the Windows process that owns this runtime directory."""
import ctypes
import hashlib
import os
from ctypes import wintypes
from threading import Thread


def claim_instance(home, open_browser):
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
    kernel.CreateEventW.restype = wintypes.HANDLE
    kernel.SetEvent.argtypes = [wintypes.HANDLE]
    kernel.SetEvent.restype = wintypes.BOOL
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel.WaitForSingleObject.restype = wintypes.DWORD

    identity = os.path.normcase(str(home.resolve())).encode("utf-8")
    name = "Local\\JarDeployManager-" + hashlib.sha256(identity).hexdigest()
    # The auto-reset event retains a notification during initialization. The OS
    # releases the owner's handle at process exit, including an abrupt shutdown.
    handle = kernel.CreateEventW(None, False, False, name)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
        try:
            if open_browser and not kernel.SetEvent(handle):
                raise ctypes.WinError(ctypes.get_last_error())
        finally:
            kernel.CloseHandle(handle)
        raise SystemExit(0)

    def listen(callback):
        def wait():
            while kernel.WaitForSingleObject(handle, 0xFFFFFFFF) == 0:
                callback()

        Thread(target=wait, name="reopen-browser", daemon=True).start()

    return listen
