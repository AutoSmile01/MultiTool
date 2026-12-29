"""Windows window helpers, taskbar pinning, clipboard, dialogs, and thread-safe JS event dispatcher."""
from __future__ import annotations

import ctypes
import json
import os
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any

import webview

APP_DIR = Path(__file__).resolve().parent
BASE_DIR = APP_DIR.parent
ICON_PATH = APP_DIR / "assets" / "icon.ico"
EXE_PATH = BASE_DIR / "MultiTool.exe"
APP_TITLE = "MultiTool"
APP_USER_MODEL_ID = "MaxP.MultiTool.App.1"

_ICON_LOCK = threading.Lock()
_ICON_APPLIED_WINDOWS: set[tuple[int, int]] = set()
_ALLOCATED_HICONS: list[int] = []
_CACHED_HICONS: tuple[int, int] | None = None
_THEME_BG_HINTS = {
    "deep-slate": "#080c14",
    "midnight-violet": "#0a0914",
    "obsidian-mono": "#09090b",
    "cyber": "#0c0608",
    "fox": "#110c0a",
    "marathone": "#050505",
    "spider-verse": "#0a0910",
    "subject-a34": "#07060c",
    "detroit": "#cfd8e3",
    "frutiger-aero": "#1898eb",
}


def get_theme_background_color(theme_id: str | None) -> str:
    return _THEME_BG_HINTS.get(str(theme_id or "deep-slate").strip(), "#080c14")


def set_windows_app_id() -> None:
    if os.name != "nt":
        return
    try:
        shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        shell32.SetCurrentProcessExplicitAppUserModelID.argtypes = [ctypes.c_wchar_p]
        shell32.SetCurrentProcessExplicitAppUserModelID.restype = ctypes.c_long
        shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)
    except Exception:
        pass


def _set_taskbar_properties(hwnd: int, *, clear: bool = False) -> None:
    """Set (or clear) Windows Taskbar AppUserModel / relaunch properties on an HWND."""
    if os.name != "nt" or not hwnd:
        return
    try:
        import uuid
        from ctypes import POINTER, Structure, byref, c_void_p, c_wchar_p, cast
        from ctypes.wintypes import DWORD, HWND, LONG, WORD

        class GUID(Structure):
            _fields_ = [
                ("Data1", DWORD),
                ("Data2", WORD),
                ("Data3", WORD),
                ("Data4", ctypes.c_ubyte * 8),
            ]

            @classmethod
            def from_str(cls, s: str) -> "GUID":
                u = uuid.UUID(s)
                return cls.from_buffer_copy(u.bytes_le)

        class PROPERTYKEY(Structure):
            _fields_ = [("fmtid", GUID), ("pid", DWORD)]

        class PROPVARIANT(Structure):
            _fields_ = [
                ("vt", WORD),
                ("wReserved1", WORD),
                ("wReserved2", WORD),
                ("wReserved3", WORD),
                ("pwszVal", c_wchar_p),
                ("pad", c_void_p),
            ]

        IID_IPropertyStore = GUID.from_str("{886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99}")
        FMTID_AppUserModel = GUID.from_str("{9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3}")

        PKEY_ID = PROPERTYKEY(FMTID_AppUserModel, 5)
        PKEY_RELAUNCH_CMD = PROPERTYKEY(FMTID_AppUserModel, 2)
        PKEY_RELAUNCH_ICON = PROPERTYKEY(FMTID_AppUserModel, 3)
        PKEY_RELAUNCH_NAME = PROPERTYKEY(FMTID_AppUserModel, 4)

        shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        shell32.SHGetPropertyStoreForWindow.argtypes = [
            HWND,
            POINTER(GUID),
            POINTER(c_void_p),
        ]
        shell32.SHGetPropertyStoreForWindow.restype = LONG

        store_ptr = c_void_p()
        hr = shell32.SHGetPropertyStoreForWindow(
            HWND(hwnd), byref(IID_IPropertyStore), byref(store_ptr)
        )
        if hr != 0 or not store_ptr.value:
            return

        vtable = cast(store_ptr, POINTER(POINTER(c_void_p))).contents
        SetValue = ctypes.WINFUNCTYPE(LONG, c_void_p, POINTER(PROPERTYKEY), POINTER(PROPVARIANT))(vtable[6])
        Commit = ctypes.WINFUNCTYPE(LONG, c_void_p)(vtable[7])
        Release = ctypes.WINFUNCTYPE(DWORD, c_void_p)(vtable[2])

        try:
            if clear:
                pv_empty = PROPVARIANT()
                pv_empty.vt = 0  # VT_EMPTY
                for pkey in (PKEY_ID, PKEY_RELAUNCH_CMD, PKEY_RELAUNCH_NAME, PKEY_RELAUNCH_ICON):
                    SetValue(store_ptr, byref(pkey), byref(pv_empty))
            else:
                def _set_str(pkey: PROPERTYKEY, value: str) -> None:
                    buf = ctypes.create_unicode_buffer(value)
                    pv = PROPVARIANT()
                    pv.vt = 31  # VT_LPWSTR
                    pv.pwszVal = cast(buf, c_wchar_p)
                    SetValue(store_ptr, byref(pkey), byref(pv))

                _set_str(PKEY_ID, APP_USER_MODEL_ID)
                if EXE_PATH.exists():
                    _set_str(PKEY_RELAUNCH_CMD, f'"{EXE_PATH}"')
                _set_str(PKEY_RELAUNCH_NAME, APP_TITLE)
                if ICON_PATH.exists():
                    _set_str(PKEY_RELAUNCH_ICON, f"{ICON_PATH},0")
            Commit(store_ptr)
        finally:
            Release(store_ptr)
    except Exception:
        pass


def configure_taskbar_relaunch(hwnd: int) -> None:
    """Tell Windows Taskbar to pin MultiTool.exe + custom icon instead of pythonw.exe.

    Must be called before the window is shown so Windows 11 Explorer measures the taskbar
    button and label width cleanly on first creation.
    """
    _set_taskbar_properties(hwnd, clear=False)


def clear_taskbar_properties(window: Any) -> None:
    """Clear per-window shell properties before destruction (recommended by Win32 docs)."""
    if os.name != "nt" or window is None:
        return
    try:
        native = getattr(window, "native", None)
        if native is None or getattr(native, "IsDisposed", False):
            return
        if not getattr(native, "IsHandleCreated", False):
            return
        hwnd = int(native.Handle.ToInt64())
        if hwnd:
            _set_taskbar_properties(hwnd, clear=True)
    except Exception:
        pass


def apply_window_icon(window: webview.Window, title: str, *, before_show: bool = False) -> None:
    if os.name != "nt" or not ICON_PATH.exists():
        return
    try:
        from ctypes import c_int, c_uint, c_void_p, c_wchar_p
        from ctypes.wintypes import BOOL, HWND, LPARAM, WPARAM

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.FindWindowW.argtypes = [c_wchar_p, c_wchar_p]
        user32.FindWindowW.restype = HWND
        user32.IsWindowVisible.argtypes = [HWND]
        user32.IsWindowVisible.restype = BOOL
        user32.GetSystemMetrics.argtypes = [c_int]
        user32.GetSystemMetrics.restype = c_int
        user32.LoadImageW.argtypes = [c_void_p, c_wchar_p, c_uint, c_int, c_int, c_uint]
        user32.LoadImageW.restype = c_void_p
        user32.PostMessageW.argtypes = [HWND, c_uint, WPARAM, LPARAM]
        user32.PostMessageW.restype = BOOL

        hwnd = 0
        native = getattr(window, "native", None)
        if native is not None:
            try:
                if getattr(native, "IsHandleCreated", True):
                    hwnd = int(native.Handle.ToInt64())
            except Exception:
                hwnd = 0
        if not hwnd:
            hwnd = int(user32.FindWindowW(None, title) or 0)
        if not hwnd:
            return

        win_key = (id(window), hwnd)
        with _ICON_LOCK:
            if win_key in _ICON_APPLIED_WINDOWS:
                return
            if len(_ICON_APPLIED_WINDOWS) > 32:
                _ICON_APPLIED_WINDOWS.clear()
            _ICON_APPLIED_WINDOWS.add(win_key)

        is_visible = bool(user32.IsWindowVisible(HWND(hwnd)))
        # Configure per-window Taskbar AppUserModel properties ONLY before the window is visible;
        # mutating IPropertyStore on an already-shown window breaks Windows 11 taskbar label width.
        if title == APP_TITLE and (before_show or not is_visible):
            configure_taskbar_relaunch(hwnd)

        if native is not None and (before_show or getattr(native, "Icon", None) is None):
            try:
                import System.Drawing  # type: ignore

                def _set_icon() -> None:
                    try:
                        if getattr(native, "IsDisposed", False):
                            return
                        old = getattr(native, "Icon", None)
                        native.Icon = System.Drawing.Icon(str(ICON_PATH))
                        if old is not None:
                            try:
                                old.Dispose()
                            except Exception:
                                pass
                    except Exception:
                        pass

                if getattr(native, "InvokeRequired", False):
                    import System  # type: ignore

                    native.BeginInvoke(System.Action(_set_icon))
                else:
                    _set_icon()
            except Exception:
                pass

        IMAGE_ICON = 1
        LR_LOADFROMFILE = 0x0010
        WM_SETICON = 0x0080
        global _CACHED_HICONS
        with _ICON_LOCK:
            cached = _CACHED_HICONS
        if cached is None:
            big_cx = max(32, int(user32.GetSystemMetrics(11) or 48))
            big_cy = max(32, int(user32.GetSystemMetrics(12) or 48))
            sm_cx = max(16, int(user32.GetSystemMetrics(49) or 16))
            sm_cy = max(16, int(user32.GetSystemMetrics(50) or 16))
            hb = int(user32.LoadImageW(None, str(ICON_PATH), IMAGE_ICON, big_cx, big_cy, LR_LOADFROMFILE) or 0)
            hs = int(user32.LoadImageW(None, str(ICON_PATH), IMAGE_ICON, sm_cx, sm_cy, LR_LOADFROMFILE) or 0)
            with _ICON_LOCK:
                if _CACHED_HICONS is None:
                    _CACHED_HICONS = (hb, hs)
                    if hb:
                        _ALLOCATED_HICONS.append(hb)
                    if hs:
                        _ALLOCATED_HICONS.append(hs)
                    cached = _CACHED_HICONS
                else:
                    cached = _CACHED_HICONS
                    user32.DestroyIcon.argtypes = [c_void_p]
                    user32.DestroyIcon.restype = BOOL
                    if hb:
                        user32.DestroyIcon(c_void_p(hb))
                    if hs:
                        user32.DestroyIcon(c_void_p(hs))
        hicon_big, hicon_small = cached
        if hicon_big:
            user32.PostMessageW(HWND(hwnd), WM_SETICON, WPARAM(1), LPARAM(hicon_big))
        if hicon_small:
            user32.PostMessageW(HWND(hwnd), WM_SETICON, WPARAM(0), LPARAM(hicon_small))
    except Exception:
        pass


def release_allocated_icons() -> None:
    if os.name != "nt":
        return
    global _CACHED_HICONS
    with _ICON_LOCK:
        handles = list(_ALLOCATED_HICONS)
        _ALLOCATED_HICONS.clear()
        _ICON_APPLIED_WINDOWS.clear()
        _CACHED_HICONS = None
    if not handles:
        return
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.DestroyIcon.argtypes = [ctypes.c_void_p]
        user32.DestroyIcon.restype = ctypes.c_bool
        for h in handles:
            try:
                user32.DestroyIcon(ctypes.c_void_p(h))
            except Exception:
                pass
    except Exception:
        pass


def bring_window_to_front(window: Any) -> None:
    if window is None:
        return
    try:
        native = getattr(window, "native", None)
        if native is not None:
            if getattr(native, "IsDisposed", False) or not getattr(native, "IsHandleCreated", False):
                return

            def _restore() -> None:
                try:
                    import System.Windows.Forms as WinForms  # type: ignore

                    if getattr(native, "IsDisposed", False):
                        return
                    if native.WindowState == WinForms.FormWindowState.Minimized:
                        native.WindowState = WinForms.FormWindowState.Normal
                    native.Show()
                    native.TopMost = True
                    native.TopMost = False
                    native.Activate()
                except Exception:
                    pass

            if getattr(native, "InvokeRequired", False):
                import System  # type: ignore

                native.BeginInvoke(System.Action(_restore))
            else:
                _restore()
            return
    except Exception:
        pass
    try:
        window.restore()
    except Exception:
        pass
    try:
        window.show()
    except Exception:
        pass


def get_file_dialog_type(kind: str) -> Any:
    """Compatible with both pywebview 5.x and 6.x."""
    fd = getattr(webview, "FileDialog", None)
    if fd is not None and hasattr(fd, kind):
        return getattr(fd, kind)
    legacy = {
        "OPEN": "OPEN_DIALOG",
        "SAVE": "SAVE_DIALOG",
        "FOLDER": "FOLDER_DIALOG",
    }[kind]
    return getattr(webview, legacy)


def copy_text_to_clipboard(text: str) -> bool:
    """Copy Unicode text reliably to Windows clipboard via Win32 API (no clip.exe encoding bugs)."""
    value = str(text or "")
    if os.name == "nt":
        try:
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

            user32.OpenClipboard.argtypes = [ctypes.c_void_p]
            user32.OpenClipboard.restype = ctypes.c_bool
            user32.EmptyClipboard.argtypes = []
            user32.EmptyClipboard.restype = ctypes.c_bool
            user32.SetClipboardData.argtypes = [ctypes.c_uint, ctypes.c_void_p]
            user32.SetClipboardData.restype = ctypes.c_void_p
            user32.CloseClipboard.argtypes = []
            user32.CloseClipboard.restype = ctypes.c_bool

            kernel32.GlobalAlloc.argtypes = [ctypes.c_uint, ctypes.c_size_t]
            kernel32.GlobalAlloc.restype = ctypes.c_void_p
            kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
            kernel32.GlobalLock.restype = ctypes.c_void_p
            kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
            kernel32.GlobalUnlock.restype = ctypes.c_bool
            kernel32.GlobalFree.argtypes = [ctypes.c_void_p]
            kernel32.GlobalFree.restype = ctypes.c_void_p

            CF_UNICODETEXT = 13
            GMEM_MOVEABLE = 0x0002

            data = (value + "\0").encode("utf-16-le")
            for _ in range(5):
                if user32.OpenClipboard(None):
                    break
                time.sleep(0.02)
            else:
                return False

            hmem = None
            try:
                user32.EmptyClipboard()
                hmem = kernel32.GlobalAlloc(GMEM_MOVEABLE, len(data))
                if not hmem:
                    return False
                ptr = kernel32.GlobalLock(hmem)
                if not ptr:
                    kernel32.GlobalFree(hmem)
                    return False
                try:
                    ctypes.memmove(ptr, data, len(data))
                finally:
                    kernel32.GlobalUnlock(hmem)
                if not user32.SetClipboardData(CF_UNICODETEXT, hmem):
                    kernel32.GlobalFree(hmem)
                    return False
                hmem = None  # owned by OS clipboard now
                return True
            finally:
                user32.CloseClipboard()
        except Exception:
            return False
    return False


def read_clipboard_text() -> tuple[bool, str | None]:
    """Read current Unicode text from Windows clipboard without disturbing non-text formats.

    Returns (has_text, text_or_none).
    """
    if os.name != "nt":
        return False, None
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

        CF_UNICODETEXT = 13
        user32.IsClipboardFormatAvailable.argtypes = [ctypes.c_uint]
        user32.IsClipboardFormatAvailable.restype = ctypes.c_bool
        if not user32.IsClipboardFormatAvailable(CF_UNICODETEXT):
            return False, None

        user32.OpenClipboard.argtypes = [ctypes.c_void_p]
        user32.OpenClipboard.restype = ctypes.c_bool
        user32.GetClipboardData.argtypes = [ctypes.c_uint]
        user32.GetClipboardData.restype = ctypes.c_void_p
        user32.CloseClipboard.argtypes = []
        user32.CloseClipboard.restype = ctypes.c_bool

        kernel32.GlobalLock.argtypes = [ctypes.c_void_p]
        kernel32.GlobalLock.restype = ctypes.c_void_p
        kernel32.GlobalUnlock.argtypes = [ctypes.c_void_p]
        kernel32.GlobalUnlock.restype = ctypes.c_bool

        for _ in range(5):
            if user32.OpenClipboard(None):
                break
            time.sleep(0.02)
        else:
            return False, None

        try:
            hdata = user32.GetClipboardData(CF_UNICODETEXT)
            if not hdata:
                return False, None
            ptr = kernel32.GlobalLock(hdata)
            if not ptr:
                return False, None
            try:
                text = ctypes.wstring_at(ptr)
                return True, str(text)
            finally:
                kernel32.GlobalUnlock(hdata)
        finally:
            user32.CloseClipboard()
    except Exception:
        return False, None


def get_foreground_window() -> int:
    if os.name != "nt":
        return 0
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.GetForegroundWindow.argtypes = []
        user32.GetForegroundWindow.restype = ctypes.c_void_p
        return int(user32.GetForegroundWindow() or 0)
    except Exception:
        return 0


def _is_process_handle_elevated(hproc: int) -> bool | None:
    try:
        advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

        TOKEN_QUERY = 0x0008
        TokenElevation = 20

        advapi32.OpenProcessToken.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_void_p),
        ]
        advapi32.OpenProcessToken.restype = ctypes.c_bool
        advapi32.GetTokenInformation.argtypes = [
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_void_p,
            ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_uint32),
        ]
        advapi32.GetTokenInformation.restype = ctypes.c_bool
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle.restype = ctypes.c_bool

        htoken = ctypes.c_void_p()
        if not advapi32.OpenProcessToken(ctypes.c_void_p(hproc), TOKEN_QUERY, ctypes.byref(htoken)):
            return None
        try:
            elev = ctypes.c_uint32(0)
            ret_len = ctypes.c_uint32(0)
            ok = advapi32.GetTokenInformation(
                htoken,
                TokenElevation,
                ctypes.byref(elev),
                ctypes.sizeof(elev),
                ctypes.byref(ret_len),
            )
            return bool(elev.value) if ok else None
        finally:
            kernel32.CloseHandle(htoken)
    except Exception:
        return None


def is_window_elevated(hwnd: int) -> bool:
    """Return True if target window runs elevated while current process is not elevated (UIPI block)."""
    if os.name != "nt" or not hwnd:
        return False
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

        kernel32.GetCurrentProcess.argtypes = []
        kernel32.GetCurrentProcess.restype = ctypes.c_void_p
        self_elevated = bool(_is_process_handle_elevated(int(kernel32.GetCurrentProcess() or 0)))
        if self_elevated:
            return False

        user32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint32)]
        user32.GetWindowThreadProcessId.restype = ctypes.c_uint32
        pid = ctypes.c_uint32(0)
        user32.GetWindowThreadProcessId(ctypes.c_void_p(hwnd), ctypes.byref(pid))
        if not pid.value or pid.value == os.getpid():
            return False

        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_bool, ctypes.c_uint32]
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle.restype = ctypes.c_bool

        hproc = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
        if not hproc:
            err = ctypes.get_last_error()
            return err == 5  # ERROR_ACCESS_DENIED
        try:
            target_elev = _is_process_handle_elevated(int(hproc))
            return bool(target_elev)
        finally:
            kernel32.CloseHandle(hproc)
    except Exception:
        return False


def wait_modifiers_released(timeout_sec: float = 0.35) -> None:
    """Wait briefly until Ctrl/Alt/Shift/Win keys are released before injecting Ctrl+V."""
    if os.name != "nt":
        return
    try:
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
        user32.GetAsyncKeyState.restype = ctypes.c_short
        mod_vks = (0x11, 0x12, 0x10, 0x5B, 0x5C)  # Ctrl, Alt, Shift, LWin, RWin
        deadline = time.monotonic() + max(0.05, float(timeout_sec))
        while time.monotonic() < deadline:
            if not any(user32.GetAsyncKeyState(vk) & 0x8000 for vk in mod_vks):
                return
            time.sleep(0.015)
    except Exception:
        pass


def send_ctrl_v() -> bool:
    """Send layout-independent Ctrl+V via Win32 SendInput."""
    if os.name != "nt":
        return False
    try:
        from ctypes import wintypes

        INPUT_KEYBOARD = 1
        KEYEVENTF_KEYUP = 0x0002
        VK_CONTROL = 0x11
        VK_V = 0x56
        ULONG_PTR = ctypes.c_uint64 if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_uint32

        class MOUSEINPUT(ctypes.Structure):
            _fields_ = [
                ("dx", wintypes.LONG),
                ("dy", wintypes.LONG),
                ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD),
                ("dwExtraInfo", ULONG_PTR),
            ]

        class KEYBDINPUT(ctypes.Structure):
            _fields_ = [
                ("wVk", wintypes.WORD),
                ("wScan", wintypes.WORD),
                ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD),
                ("dwExtraInfo", ULONG_PTR),
            ]

        class HARDWAREINPUT(ctypes.Structure):
            _fields_ = [
                ("uMsg", wintypes.DWORD),
                ("wParamL", wintypes.WORD),
                ("wParamH", wintypes.WORD),
            ]

        class _INPUTUNION(ctypes.Union):
            _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]

        class INPUT(ctypes.Structure):
            _anonymous_ = ("u",)
            _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]

        def _kb(vk: int, flags: int = 0) -> INPUT:
            inp = INPUT()
            inp.type = INPUT_KEYBOARD
            inp.ki = KEYBDINPUT(wVk=vk, wScan=0, dwFlags=flags, time=0, dwExtraInfo=0)
            return inp

        events = (INPUT * 4)(
            _kb(VK_CONTROL, 0),
            _kb(VK_V, 0),
            _kb(VK_V, KEYEVENTF_KEYUP),
            _kb(VK_CONTROL, KEYEVENTF_KEYUP),
        )
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
        user32.SendInput.restype = wintypes.UINT
        sent = int(user32.SendInput(4, events, ctypes.sizeof(INPUT)))
        return sent == 4
    except Exception:
        return False


def paste_text_to_active_window(
    text: str,
    *,
    target_hwnd: int = 0,
    restore_clipboard: bool = True,
) -> dict[str, Any]:
    """Paste text into active window via clipboard + Ctrl+V, preserving prior clipboard text."""
    value = str(text or "")
    if not value:
        return {"ok": False, "pasted": False, "copied_only": False, "error": "Пустой текст"}

    cur_fg = int(get_foreground_window() or 0)
    fg = cur_fg if cur_fg else int(target_hwnd or 0)
    if fg and is_window_elevated(fg):
        copied = copy_text_to_clipboard(value)
        return {
            "ok": copied,
            "pasted": False,
            "copied_only": True,
            "reason": "elevated",
        }

    had_prev_text = False
    prev_text: str | None = None
    if restore_clipboard:
        had_prev_text, prev_text = read_clipboard_text()

    if not copy_text_to_clipboard(value):
        return {
            "ok": False,
            "pasted": False,
            "copied_only": False,
            "error": "Не удалось записать текст в буфер обмена",
        }

    wait_modifiers_released(0.35)
    if not send_ctrl_v():
        return {
            "ok": True,
            "pasted": False,
            "copied_only": True,
            "reason": "sendinput_failed",
        }

    if restore_clipboard and had_prev_text and prev_text is not None:
        def _restore() -> None:
            has_now, cur_now = read_clipboard_text()
            if has_now and cur_now == value:
                copy_text_to_clipboard(prev_text)

        t = threading.Timer(0.25, _restore)
        t.daemon = True
        t.start()

    return {"ok": True, "pasted": True, "copied_only": False}


def play_dictation_sound(kind: str) -> None:
    """Non-blocking short audio cue for dictation start/done/cancel/error."""
    if os.name != "nt":
        return
    tones = {
        "start": (660, 65),
        "done": (880, 75),
        "cancel": (390, 70),
        "error": (320, 110),
    }
    freq, dur = tones.get(kind, (660, 65))

    def _beep() -> None:
        try:
            import winsound

            winsound.Beep(freq, dur)
        except Exception:
            pass

    threading.Thread(target=_beep, daemon=True, name="MultiTool-DictationBeep").start()


_PURE_COALESCIBLE_EVENTS = {
    "render_sample",
    "transcribe_progress",
    "live_transcript",
    "converter_video_progress",
}
_FILE_PROGRESS_EVENTS = {
    "converter_batch_progress",
    "converter_audio_progress",
    "upscaler_progress",
}
_MODEL_PROGRESS_EVENTS = {
    "converter_model_progress",
    "upscaler_model_progress",
}
_COALESCIBLE_EVENTS = (
    _PURE_COALESCIBLE_EVENTS | _FILE_PROGRESS_EVENTS | _MODEL_PROGRESS_EVENTS
)
_NOISY_EVENTS = {"render_log"}


def _event_coalesce_keys(
    window: Any, event_name: str, payload: Any
) -> tuple[tuple[Any, ...] | None, tuple[Any, ...] | None]:
    """Return (evict_key, store_key) for queue coalescing.

    Terminal per-file/per-model events evict stale intermediate progress ticks
    for the same entity, but store_key=None ensures terminal events are never
    evicted by subsequent events.
    """
    if event_name not in _COALESCIBLE_EVENTS:
        return None, None
    win_id = id(window)
    if event_name in _PURE_COALESCIBLE_EVENTS:
        key = (win_id, event_name, None)
        return key, key
    if event_name in _FILE_PROGRESS_EVENTS:
        if not isinstance(payload, dict):
            return None, None
        entity = payload.get("file_index")
        if entity is None:
            entity = payload.get("file_path")
        key = (win_id, event_name, entity)
        if payload.get("file_status") == "processing":
            return key, key
        return key, None
    if event_name in _MODEL_PROGRESS_EVENTS:
        if not isinstance(payload, dict):
            return None, None
        entity = payload.get("model_id")
        key = (win_id, event_name, entity)
        if payload.get("status") == "downloading":
            return key, key
        return key, None
    return None, None


class WindowEventDispatcher:
    """Single-worker async event pump so backend emits never block render/recording threads.

    Noisy events (like render_log) are capped separately and can never evict critical state events.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._critical_queue: deque[tuple[Any, str, str, tuple[Any, ...] | None]] = deque()
        self._noisy_queue: deque[tuple[Any, str, str]] = deque()
        self._ready_windows: set[int] = set()
        self._closed_windows: set[int] = set()
        self._stop = False
        self._thread = threading.Thread(
            target=self._run, daemon=True, name="MultiTool-EventPump"
        )
        self._thread.start()

    def mark_ready(self, window: Any) -> None:
        if window is None:
            return
        win_id = id(window)
        with self._lock:
            self._closed_windows.discard(win_id)
            self._ready_windows.add(win_id)

    def mark_closed(self, window: Any) -> None:
        if window is None:
            return
        win_id = id(window)
        with self._lock:
            self._closed_windows.add(win_id)
            self._ready_windows.discard(win_id)
            self._critical_queue = deque(
                item for item in self._critical_queue if id(item[0]) != win_id
            )
            self._noisy_queue = deque(
                item for item in self._noisy_queue if id(item[0]) != win_id
            )

    def _is_window_ready_unlocked(self, win: Any) -> bool:
        if win is None:
            return False
        win_id = id(win)
        if win_id in self._closed_windows:
            return False
        try:
            closed = getattr(getattr(win, "events", None), "closed", None)
            if closed is not None and callable(getattr(closed, "is_set", None)) and closed.is_set():
                return False
            native = getattr(win, "native", None)
            if native is not None:
                if bool(getattr(native, "IsDisposed", False)) or bool(getattr(native, "Disposing", False)):
                    return False
                if hasattr(native, "IsHandleCreated") and not bool(getattr(native, "IsHandleCreated")):
                    return False
        except Exception:
            pass
        if win_id in self._ready_windows:
            return True
        try:
            loaded = getattr(getattr(win, "events", None), "loaded", None)
            if loaded is not None and callable(getattr(loaded, "is_set", None)):
                return bool(loaded.is_set())
        except Exception:
            return False
        return False

    def enqueue(self, window: Any, event_name: str, payload: Any) -> None:
        if window is None:
            return
        try:
            data = json.dumps(payload, ensure_ascii=False)
        except Exception:
            return
        with self._cond:
            if self._stop or not self._is_window_ready_unlocked(window):
                return
            if event_name in _NOISY_EVENTS:
                if len(self._noisy_queue) >= 120:
                    self._noisy_queue.popleft()
                self._noisy_queue.append((window, event_name, data))
            else:
                evict_key, store_key = _event_coalesce_keys(window, event_name, payload)
                if evict_key is not None:
                    self._critical_queue = deque(
                        item
                        for item in self._critical_queue
                        if item[3] != evict_key
                    )
                if len(self._critical_queue) >= 400:
                    self._critical_queue.popleft()
                self._critical_queue.append((window, event_name, data, store_key))
            self._cond.notify()

    def stop(self) -> None:
        with self._cond:
            self._stop = True
            self._critical_queue.clear()
            self._noisy_queue.clear()
            self._ready_windows.clear()
            self._closed_windows.clear()
            self._cond.notify_all()

    def _run(self) -> None:
        while True:
            with self._cond:
                while not self._critical_queue and not self._noisy_queue and not self._stop:
                    self._cond.wait(timeout=0.5)
                if self._stop:
                    return
                if self._critical_queue:
                    win, event_name, data, _ = self._critical_queue.popleft()
                else:
                    win, event_name, data = self._noisy_queue.popleft()
                if not self._is_window_ready_unlocked(win):
                    continue
            js = (
                f"window.__onBackendEvent && "
                f"window.__onBackendEvent({json.dumps(event_name)}, {data});"
            )
            try:
                win.evaluate_js(js)
            except Exception:
                pass
