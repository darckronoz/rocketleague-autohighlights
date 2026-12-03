"""Keep Rocket League's window in the foreground: the game mutes its sound while it is not focused.

Runs with Windows Python: it uses the Windows user32 API.
"""

import ctypes
import time
from ctypes import wintypes

from errors import SetupError

# Rocket League runs on Unreal Engine 3, whose game window has this class.
WINDOW_CLASS = "LaunchUnrealUWindowsClient"
SW_RESTORE = 9
VK_MENU = 0x12
KEYEVENTF_KEYUP = 0x0002
FOCUS_TIMEOUT_SECONDS = 5
POLL_INTERVAL_SECONDS = 0.2

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_user32.FindWindowW.argtypes = (wintypes.LPCWSTR, wintypes.LPCWSTR)
_user32.FindWindowW.restype = wintypes.HWND
_user32.GetForegroundWindow.restype = wintypes.HWND
_user32.SetForegroundWindow.argtypes = (wintypes.HWND,)
_user32.IsIconic.argtypes = (wintypes.HWND,)
_user32.ShowWindow.argtypes = (wintypes.HWND, ctypes.c_int)
_user32.keybd_event.argtypes = (wintypes.BYTE, wintypes.BYTE, wintypes.DWORD, ctypes.c_void_p)


def _window() -> int:
    window = _user32.FindWindowW(WINDOW_CLASS, None)
    if not window:
        raise SetupError("Rocket League's window was not found. Open Rocket League first.")
    return window


def is_focused() -> bool:
    return _user32.GetForegroundWindow() == _window()


def focus() -> None:
    """Bring Rocket League to the foreground."""
    window = _window()
    if _user32.GetForegroundWindow() == window:
        return
    if _user32.IsIconic(window):
        _user32.ShowWindow(window, SW_RESTORE)
    # Windows only lets the process that received the last input event take the foreground,
    # and a synthetic Alt press counts as one.
    _user32.keybd_event(VK_MENU, 0, 0, None)
    _user32.keybd_event(VK_MENU, 0, KEYEVENTF_KEYUP, None)
    _user32.SetForegroundWindow(window)
    deadline = time.monotonic() + FOCUS_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        if _user32.GetForegroundWindow() == window:
            return
        time.sleep(POLL_INTERVAL_SECONDS)
    raise SetupError("Could not bring Rocket League to the foreground.")
