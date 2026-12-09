"""Register benchmark shortcuts only while the official Clash window has focus."""

import ctypes
from ctypes import wintypes

from windows_clash import is_clash_process


WM_HOTKEY = 0x0312
PM_REMOVE = 0x0001
MOD_ALT, MOD_CONTROL, MOD_SHIFT, MOD_NOREPEAT = 0x0001, 0x0002, 0x0004, 0x4000
HOTKEYS = {100: (MOD_CONTROL | MOD_ALT, 'selected'),
           101: (MOD_CONTROL | MOD_ALT | MOD_SHIFT, 'group')}
VK_T = ord('T')


def watch_hotkeys(quit_requested, trigger):
    user32 = ctypes.WinDLL('user32', use_last_error=True)
    user32.GetForegroundWindow.restype = wintypes.HWND
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
    user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.PeekMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND,
                                    wintypes.UINT, wintypes.UINT, wintypes.UINT]
    def is_clash_window(window):
        if not window:
            return False
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(window, ctypes.byref(pid))
        return is_clash_process(pid.value)

    window, registered = None, set()
    msg = wintypes.MSG()
    user32.PeekMessageW(ctypes.byref(msg), None, WM_HOTKEY, WM_HOTKEY, PM_REMOVE)
    try:
        while not quit_requested.is_set():
            current = user32.GetForegroundWindow()
            if current != window:
                window = current
                for hotkey in registered:
                    user32.UnregisterHotKey(None, hotkey)
                registered.clear()
                if is_clash_window(window):
                    for hotkey, (modifiers, _) in HOTKEYS.items():
                        if user32.RegisterHotKey(None, hotkey, modifiers | MOD_NOREPEAT, VK_T):
                            registered.add(hotkey)
            while user32.PeekMessageW(ctypes.byref(msg), None, WM_HOTKEY, WM_HOTKEY, PM_REMOVE):
                if msg.wParam in registered and window == user32.GetForegroundWindow():
                    trigger(HOTKEYS[msg.wParam][1])
            quit_requested.wait(0.10)
    finally:
        for hotkey in registered:
            user32.UnregisterHotKey(None, hotkey)
