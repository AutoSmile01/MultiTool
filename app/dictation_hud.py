"""Floating non-activating Win32 HUD pill for Push-to-Type dictation."""
from __future__ import annotations

import ctypes
import math
import os
import threading
import time
from typing import Any, Callable


def _hex_to_colorref(hex_color: str, fallback: int = 0x00140C08) -> int:
    clean = str(hex_color or "").strip().lstrip("#")
    if len(clean) != 6:
        return fallback
    try:
        r = int(clean[0:2], 16)
        g = int(clean[2:4], 16)
        b = int(clean[4:6], 16)
        return (b << 16) | (g << 8) | r  # Win32 COLORREF is 0x00BBGGRR
    except ValueError:
        return fallback


class DictationHUD:
    """Compact always-on-top Win32 pill that never steals focus (WS_EX_NOACTIVATE)."""

    _WIDTH = 248
    _HEIGHT = 40
    _WM_APP_UPDATE = 0x8010
    _WM_APP_HIDE = 0x8011
    _WM_APP_QUIT = 0x8012
    _TIMER_ID = 1

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._mode: str = "hidden"  # hidden | recording | transcribing | status
        self._position: str = "bottom"  # bottom | top | hidden
        self._bg_colorref: int = _hex_to_colorref("#0f1624")
        self._accent_colorref: int = _hex_to_colorref("#3b82f6")
        self._status_text: str = ""
        self._status_kind: str = "info"
        self._status_expires_at: float = 0.0
        self._target_hwnd: int = 0
        self._get_status_fn: Callable[[], dict[str, Any]] | None = None
        self._anim_phase: float = 0.0

        self._thread: threading.Thread | None = None
        self._hwnd: int = 0
        self._ready = threading.Event()
        self._stopped = False

    def _ensure_thread(self) -> bool:
        if os.name != "nt":
            return False
        with self._lock:
            if self._stopped:
                return False
            if self._thread is not None and self._thread.is_alive():
                return bool(self._hwnd)
            self._ready.clear()
            self._thread = threading.Thread(
                target=self._run_win32_loop,
                daemon=True,
                name="MultiTool-DictationHUD",
            )
            self._thread.start()
        self._ready.wait(timeout=2.0)
        return bool(self._hwnd)

    def show_recording(
        self,
        *,
        position: str = "bottom",
        bg_hex: str = "#0f1624",
        accent_hex: str = "#3b82f6",
        get_status_fn: Callable[[], dict[str, Any]] | None = None,
        target_hwnd: int = 0,
    ) -> None:
        if position == "hidden":
            with self._lock:
                self._position = "hidden"
            self.hide()
            return
        if os.name != "nt":
            return
        with self._lock:
            self._mode = "recording"
            self._position = position if position in ("bottom", "top") else "bottom"
            self._bg_colorref = _hex_to_colorref(bg_hex, 0x0024160F)
            self._accent_colorref = _hex_to_colorref(accent_hex, 0x00F6823B)
            self._get_status_fn = get_status_fn
            self._target_hwnd = int(target_hwnd or 0)
            self._status_expires_at = 0.0
        if self._ensure_thread():
            self._post(self._WM_APP_UPDATE)

    def show_transcribing(self, label: str = "Распознавание...") -> None:
        if os.name != "nt":
            return
        with self._lock:
            if self._position == "hidden":
                return
            self._mode = "transcribing"
            self._status_text = str(label or "Распознавание...")
            self._status_expires_at = 0.0
        if self._ensure_thread():
            self._post(self._WM_APP_UPDATE)

    def show_status(
        self,
        text: str,
        *,
        kind: str = "info",
        duration_sec: float = 1.6,
        position: str | None = None,
        bg_hex: str | None = None,
        accent_hex: str | None = None,
        target_hwnd: int | None = None,
    ) -> None:
        if os.name != "nt":
            return
        with self._lock:
            if position is not None:
                self._position = position
            if self._position == "hidden":
                return
            if bg_hex:
                self._bg_colorref = _hex_to_colorref(bg_hex, self._bg_colorref)
            if accent_hex:
                self._accent_colorref = _hex_to_colorref(accent_hex, self._accent_colorref)
            if target_hwnd is not None:
                self._target_hwnd = int(target_hwnd or 0)
            self._mode = "status"
            self._status_text = str(text or "")
            self._status_kind = kind
            self._status_expires_at = time.monotonic() + max(0.4, float(duration_sec))
        if self._ensure_thread():
            self._post(self._WM_APP_UPDATE)

    def hide(self) -> None:
        with self._lock:
            self._mode = "hidden"
            self._status_expires_at = 0.0
            hwnd = self._hwnd
        if hwnd and os.name == "nt":
            self._post(self._WM_APP_HIDE)

    def stop(self) -> None:
        with self._lock:
            self._stopped = True
            self._mode = "hidden"
            hwnd = self._hwnd
            th = self._thread
        if hwnd and os.name == "nt":
            self._post(self._WM_APP_QUIT)
        if th is not None and th.is_alive() and th is not threading.current_thread():
            th.join(timeout=1.5)

    def _post(self, msg: int) -> None:
        hwnd = self._hwnd
        if not hwnd:
            return
        try:
            from ctypes import wintypes

            user32 = ctypes.WinDLL("user32", use_last_error=True)
            user32.PostMessageW.argtypes = [
                wintypes.HWND,
                wintypes.UINT,
                wintypes.WPARAM,
                wintypes.LPARAM,
            ]
            user32.PostMessageW.restype = wintypes.BOOL
            user32.PostMessageW(hwnd, msg, 0, 0)
        except Exception:
            pass

    def _run_win32_loop(self) -> None:
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

        LRESULT = ctypes.c_ssize_t
        WNDPROC = ctypes.WINFUNCTYPE(
            LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
        )

        class WNDCLASSEXW(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.UINT),
                ("style", wintypes.UINT),
                ("lpfnWndProc", WNDPROC),
                ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int),
                ("hInstance", wintypes.HINSTANCE),
                ("hIcon", wintypes.HICON),
                ("hCursor", wintypes.HANDLE),
                ("hbrBackground", wintypes.HBRUSH),
                ("lpszMenuName", wintypes.LPCWSTR),
                ("lpszClassName", wintypes.LPCWSTR),
                ("hIconSm", wintypes.HICON),
            ]

        class PAINTSTRUCT(ctypes.Structure):
            _fields_ = [
                ("hdc", wintypes.HDC),
                ("fErase", wintypes.BOOL),
                ("rcPaint", wintypes.RECT),
                ("fRestore", wintypes.BOOL),
                ("fIncUpdate", wintypes.BOOL),
                ("rgbReserved", ctypes.c_byte * 32),
            ]

        class MONITORINFO(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD),
                ("rcMonitor", wintypes.RECT),
                ("rcWork", wintypes.RECT),
                ("dwFlags", wintypes.DWORD),
            ]

        WS_POPUP = 0x80000000
        WS_EX_TOPMOST = 0x00000008
        WS_EX_TOOLWINDOW = 0x00000080
        WS_EX_LAYERED = 0x00080000
        WS_EX_NOACTIVATE = 0x08000000
        LWA_ALPHA = 0x00000002
        SW_HIDE = 0
        SW_SHOWNOACTIVATE = 4
        SWP_NOACTIVATE = 0x0010
        SWP_NOSIZE = 0x0001
        HWND_TOPMOST = ctypes.c_void_p(-1)
        WM_PAINT = 0x000F
        WM_TIMER = 0x0113
        WM_DESTROY = 0x0002
        WM_MOUSEACTIVATE = 0x0021
        MA_NOACTIVATE = 3
        MONITOR_DEFAULTTONEAREST = 2
        TRANSPARENT = 1
        DT_LEFT = 0x0000
        DT_RIGHT = 0x0002
        DT_VCENTER = 0x0004
        DT_SINGLELINE = 0x0020
        DT_END_ELLIPSIS = 0x8000
        SRCCOPY = 0x00CC0020

        kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        kernel32.GetModuleHandleW.restype = wintypes.HMODULE

        user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
        user32.DefWindowProcW.restype = LRESULT
        user32.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
        user32.RegisterClassExW.restype = wintypes.ATOM
        user32.UnregisterClassW.argtypes = [wintypes.LPCWSTR, wintypes.HINSTANCE]
        user32.UnregisterClassW.restype = wintypes.BOOL
        user32.CreateWindowExW.argtypes = [
            wintypes.DWORD,
            wintypes.LPCWSTR,
            wintypes.LPCWSTR,
            wintypes.DWORD,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.HWND,
            wintypes.HMENU,
            wintypes.HINSTANCE,
            wintypes.LPVOID,
        ]
        user32.CreateWindowExW.restype = wintypes.HWND
        user32.DestroyWindow.argtypes = [wintypes.HWND]
        user32.DestroyWindow.restype = wintypes.BOOL
        user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.ShowWindow.restype = wintypes.BOOL
        user32.SetWindowPos.argtypes = [
            wintypes.HWND, ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
            ctypes.c_int, ctypes.c_int, wintypes.UINT,
        ]
        user32.SetWindowPos.restype = wintypes.BOOL
        user32.SetWindowRgn.argtypes = [wintypes.HWND, wintypes.HRGN, wintypes.BOOL]
        user32.SetWindowRgn.restype = ctypes.c_int
        user32.SetLayeredWindowAttributes.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_ubyte, wintypes.DWORD]
        user32.SetLayeredWindowAttributes.restype = wintypes.BOOL
        user32.SetTimer.argtypes = [wintypes.HWND, ctypes.c_size_t, wintypes.UINT, ctypes.c_void_p]
        user32.SetTimer.restype = ctypes.c_size_t
        user32.KillTimer.argtypes = [wintypes.HWND, ctypes.c_size_t]
        user32.KillTimer.restype = wintypes.BOOL
        user32.InvalidateRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT), wintypes.BOOL]
        user32.InvalidateRect.restype = wintypes.BOOL
        user32.BeginPaint.argtypes = [wintypes.HWND, ctypes.POINTER(PAINTSTRUCT)]
        user32.BeginPaint.restype = wintypes.HDC
        user32.EndPaint.argtypes = [wintypes.HWND, ctypes.POINTER(PAINTSTRUCT)]
        user32.EndPaint.restype = wintypes.BOOL
        user32.GetMessageW.argtypes = [
            ctypes.POINTER(wintypes.MSG),
            wintypes.HWND,
            wintypes.UINT,
            wintypes.UINT,
        ]
        user32.GetMessageW.restype = ctypes.c_int
        user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
        user32.TranslateMessage.restype = wintypes.BOOL
        user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
        user32.DispatchMessageW.restype = LRESULT
        user32.PostQuitMessage.argtypes = [ctypes.c_int]
        user32.PostQuitMessage.restype = None
        user32.GetSystemMetrics.argtypes = [ctypes.c_int]
        user32.GetSystemMetrics.restype = ctypes.c_int
        user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
        user32.MonitorFromWindow.restype = wintypes.HANDLE
        user32.GetMonitorInfoW.argtypes = [wintypes.HANDLE, ctypes.POINTER(MONITORINFO)]
        user32.GetMonitorInfoW.restype = wintypes.BOOL
        user32.DrawTextW.argtypes = [
            wintypes.HDC, wintypes.LPCWSTR, ctypes.c_int, ctypes.POINTER(wintypes.RECT), wintypes.UINT,
        ]
        user32.DrawTextW.restype = ctypes.c_int

        gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
        gdi32.CreateCompatibleDC.restype = wintypes.HDC
        gdi32.DeleteDC.argtypes = [wintypes.HDC]
        gdi32.DeleteDC.restype = wintypes.BOOL
        gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
        gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
        gdi32.BitBlt.argtypes = [
            wintypes.HDC,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.HDC,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.DWORD,
        ]
        gdi32.BitBlt.restype = wintypes.BOOL
        gdi32.RoundRect.argtypes = [
            wintypes.HDC,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
        ]
        gdi32.RoundRect.restype = wintypes.BOOL
        gdi32.Ellipse.argtypes = [
            wintypes.HDC,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
        ]
        gdi32.Ellipse.restype = wintypes.BOOL
        gdi32.SetBkMode.argtypes = [wintypes.HDC, ctypes.c_int]
        gdi32.SetBkMode.restype = ctypes.c_int
        gdi32.SetTextColor.argtypes = [wintypes.HDC, wintypes.DWORD]
        gdi32.SetTextColor.restype = wintypes.DWORD
        gdi32.CreateFontW.argtypes = [
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD,
            wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, wintypes.LPCWSTR,
        ]
        gdi32.CreateFontW.restype = wintypes.HFONT
        gdi32.CreateSolidBrush.argtypes = [wintypes.DWORD]
        gdi32.CreateSolidBrush.restype = wintypes.HBRUSH
        gdi32.CreatePen.argtypes = [ctypes.c_int, ctypes.c_int, wintypes.DWORD]
        gdi32.CreatePen.restype = wintypes.HPEN
        gdi32.CreateRoundRectRgn.argtypes = [
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        ]
        gdi32.CreateRoundRectRgn.restype = wintypes.HRGN
        gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
        gdi32.SelectObject.restype = wintypes.HGDIOBJ
        gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
        gdi32.DeleteObject.restype = wintypes.BOOL

        font_main = gdi32.CreateFontW(-13, 0, 0, 0, 600, 0, 0, 0, 1, 0, 0, 5, 0, "Segoe UI")
        font_hint = gdi32.CreateFontW(-11, 0, 0, 0, 400, 0, 0, 0, 1, 0, 0, 5, 0, "Segoe UI")

        def _position_window(hwnd: int, position: str, target_hwnd: int) -> None:
            mon = user32.MonitorFromWindow(
                ctypes.c_void_p(target_hwnd) if target_hwnd else None,
                MONITOR_DEFAULTTONEAREST,
            )
            mi = MONITORINFO()
            mi.cbSize = ctypes.sizeof(MONITORINFO)
            if mon and user32.GetMonitorInfoW(mon, ctypes.byref(mi)):
                left, top, right, bottom = mi.rcWork.left, mi.rcWork.top, mi.rcWork.right, mi.rcWork.bottom
            else:
                left, top, right, bottom = 0, 0, user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)
            x = left + max(0, ((right - left) - self._WIDTH) // 2)
            y = (top + 20) if position == "top" else (bottom - self._HEIGHT - 18)
            user32.SetWindowPos(
                hwnd, HWND_TOPMOST, int(x), int(y), self._WIDTH, self._HEIGHT, SWP_NOSIZE | SWP_NOACTIVATE
            )

        def _paint(hwnd: int) -> None:
            ps = PAINTSTRUCT()
            hdc = user32.BeginPaint(hwnd, ctypes.byref(ps))
            if not hdc:
                return
            try:
                w, h = self._WIDTH, self._HEIGHT
                mem_dc = gdi32.CreateCompatibleDC(hdc)
                if not mem_dc:
                    return
                bmp = gdi32.CreateCompatibleBitmap(hdc, w, h)
                if not bmp:
                    gdi32.DeleteDC(mem_dc)
                    return
                old_bmp = gdi32.SelectObject(mem_dc, bmp)
                try:
                    with self._lock:
                        mode = self._mode
                        bg_col = self._bg_colorref
                        acc_col = self._accent_colorref
                        status_text = self._status_text
                        status_kind = self._status_kind
                        status_fn = self._get_status_fn
                        phase = self._anim_phase

                    bg_brush = gdi32.CreateSolidBrush(bg_col)
                    border_pen = gdi32.CreatePen(0, 1, 0x004A3B2F)
                    old_br = gdi32.SelectObject(mem_dc, bg_brush)
                    old_pen = gdi32.SelectObject(mem_dc, border_pen)
                    gdi32.RoundRect(mem_dc, 0, 0, w, h, 20, 20)
                    gdi32.SelectObject(mem_dc, old_br)
                    gdi32.SelectObject(mem_dc, old_pen)
                    gdi32.DeleteObject(bg_brush)
                    gdi32.DeleteObject(border_pen)

                    gdi32.SetBkMode(mem_dc, TRANSPARENT)

                    if mode == "recording":
                        st = status_fn() if callable(status_fn) else {}
                        elapsed = float(st.get("elapsed") or 0.0)
                        level = float(st.get("level") or 0.0)
                        mins, secs = divmod(max(0, int(elapsed)), 60)
                        timer_str = f"{mins:02d}:{secs:02d}"

                        # Pulsing red dot
                        pulse = 0.5 + 0.5 * math.sin(phase * 4.5)
                        r_val = int(190 + 65 * pulse)
                        dot_col = (68 << 16) | (68 << 8) | min(255, r_val)
                        dot_br = gdi32.CreateSolidBrush(dot_col)
                        dot_pen = gdi32.CreatePen(0, 1, dot_col)
                        ob = gdi32.SelectObject(mem_dc, dot_br)
                        op = gdi32.SelectObject(mem_dc, dot_pen)
                        gdi32.Ellipse(mem_dc, 14, 15, 24, 25)
                        gdi32.SelectObject(mem_dc, ob)
                        gdi32.SelectObject(mem_dc, op)
                        gdi32.DeleteObject(dot_br)
                        gdi32.DeleteObject(dot_pen)

                        # Mini live waveform bars (7 bars)
                        bar_br = gdi32.CreateSolidBrush(acc_col)
                        bar_pen = gdi32.CreatePen(0, 1, acc_col)
                        ob = gdi32.SelectObject(mem_dc, bar_br)
                        op = gdi32.SelectObject(mem_dc, bar_pen)
                        for idx in range(7):
                            wave = 0.35 + 0.65 * abs(math.sin(phase * 3.0 + idx * 0.7))
                            bh = max(4, min(22, int(4 + level * 20 * wave)))
                            bx = 32 + idx * 6
                            by = (h - bh) // 2
                            gdi32.RoundRect(mem_dc, bx, by, bx + 3, by + bh, 2, 2)
                        gdi32.SelectObject(mem_dc, ob)
                        gdi32.SelectObject(mem_dc, op)
                        gdi32.DeleteObject(bar_br)
                        gdi32.DeleteObject(bar_pen)

                        # Elapsed timer
                        old_font = gdi32.SelectObject(mem_dc, font_main)
                        gdi32.SetTextColor(mem_dc, 0x00F5F2EE)
                        rc_t = wintypes.RECT(80, 0, 134, h)
                        user32.DrawTextW(mem_dc, timer_str, -1, ctypes.byref(rc_t), DT_LEFT | DT_VCENTER | DT_SINGLELINE)

                        # Esc hint
                        gdi32.SelectObject(mem_dc, font_hint)
                        gdi32.SetTextColor(mem_dc, 0x00B8A394)
                        rc_h = wintypes.RECT(134, 0, w - 14, h)
                        user32.DrawTextW(mem_dc, "Esc - отмена", -1, ctypes.byref(rc_h), DT_RIGHT | DT_VCENTER | DT_SINGLELINE)
                        gdi32.SelectObject(mem_dc, old_font)

                    elif mode == "transcribing":
                        # Sliding accent progress bar at bottom
                        bar_w = 64
                        pos_x = 16 + int(((math.sin(phase * 3.2) + 1.0) * 0.5) * (w - 32 - bar_w))
                        acc_br = gdi32.CreateSolidBrush(acc_col)
                        acc_pen = gdi32.CreatePen(0, 1, acc_col)
                        ob = gdi32.SelectObject(mem_dc, acc_br)
                        op = gdi32.SelectObject(mem_dc, acc_pen)
                        gdi32.RoundRect(mem_dc, pos_x, h - 6, pos_x + bar_w, h - 3, 2, 2)
                        gdi32.SelectObject(mem_dc, ob)
                        gdi32.SelectObject(mem_dc, op)
                        gdi32.DeleteObject(acc_br)
                        gdi32.DeleteObject(acc_pen)

                        old_font = gdi32.SelectObject(mem_dc, font_main)
                        gdi32.SetTextColor(mem_dc, 0x00F5F2EE)
                        rc = wintypes.RECT(16, 0, w - 16, h - 4)
                        user32.DrawTextW(
                            mem_dc,
                            status_text or "Распознавание...",
                            -1,
                            ctypes.byref(rc),
                            DT_LEFT | DT_VCENTER | DT_SINGLELINE | DT_END_ELLIPSIS,
                        )
                        gdi32.SelectObject(mem_dc, old_font)
                    else:
                        dot_map = {
                            "error": 0x004444EF,
                            "warning": 0x000B9EF5,
                            "success": 0x0081B910,
                        }
                        dot_col = dot_map.get(status_kind, acc_col)
                        dot_br = gdi32.CreateSolidBrush(dot_col)
                        dot_pen = gdi32.CreatePen(0, 1, dot_col)
                        ob = gdi32.SelectObject(mem_dc, dot_br)
                        op = gdi32.SelectObject(mem_dc, dot_pen)
                        gdi32.Ellipse(mem_dc, 14, 15, 24, 25)
                        gdi32.SelectObject(mem_dc, ob)
                        gdi32.SelectObject(mem_dc, op)
                        gdi32.DeleteObject(dot_br)
                        gdi32.DeleteObject(dot_pen)

                        old_font = gdi32.SelectObject(mem_dc, font_main)
                        gdi32.SetTextColor(mem_dc, 0x00F5F2EE)
                        rc = wintypes.RECT(32, 0, w - 14, h)
                        user32.DrawTextW(
                            mem_dc,
                            status_text,
                            -1,
                            ctypes.byref(rc),
                            DT_LEFT | DT_VCENTER | DT_SINGLELINE | DT_END_ELLIPSIS,
                        )
                        gdi32.SelectObject(mem_dc, old_font)

                    gdi32.BitBlt(hdc, 0, 0, w, h, mem_dc, 0, 0, SRCCOPY)
                finally:
                    gdi32.SelectObject(mem_dc, old_bmp)
                    gdi32.DeleteObject(bmp)
                    gdi32.DeleteDC(mem_dc)
            finally:
                user32.EndPaint(hwnd, ctypes.byref(ps))

        def _wnd_proc(hwnd: int, msg: int, wparam: int, lparam: int) -> int:
            try:
                if msg == WM_MOUSEACTIVATE:
                    return MA_NOACTIVATE
                if msg == self._WM_APP_UPDATE:
                    with self._lock:
                        mode = self._mode
                        pos = self._position
                        thwnd = self._target_hwnd
                    if mode == "hidden" or pos == "hidden":
                        user32.KillTimer(hwnd, self._TIMER_ID)
                        user32.ShowWindow(hwnd, SW_HIDE)
                    else:
                        _position_window(hwnd, pos, thwnd)
                        user32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
                        user32.SetTimer(hwnd, self._TIMER_ID, 50, None)
                        user32.InvalidateRect(hwnd, None, False)
                    return 0
                if msg == self._WM_APP_HIDE:
                    user32.KillTimer(hwnd, self._TIMER_ID)
                    user32.ShowWindow(hwnd, SW_HIDE)
                    return 0
                if msg == self._WM_APP_QUIT:
                    user32.KillTimer(hwnd, self._TIMER_ID)
                    user32.DestroyWindow(hwnd)
                    return 0
                if msg == WM_TIMER:
                    with self._lock:
                        self._anim_phase += 0.12
                        mode = self._mode
                        exp = self._status_expires_at
                    if mode == "status" and exp > 0 and time.monotonic() >= exp:
                        with self._lock:
                            self._mode = "hidden"
                            self._status_expires_at = 0.0
                        user32.KillTimer(hwnd, self._TIMER_ID)
                        user32.ShowWindow(hwnd, SW_HIDE)
                        return 0
                    if mode != "hidden":
                        user32.InvalidateRect(hwnd, None, False)
                    return 0
                if msg == WM_PAINT:
                    _paint(hwnd)
                    return 0
                if msg == WM_DESTROY:
                    user32.PostQuitMessage(0)
                    return 0
                return int(user32.DefWindowProcW(hwnd, msg, wparam, lparam))
            except Exception:
                try:
                    return int(user32.DefWindowProcW(hwnd, msg, wparam, lparam))
                except Exception:
                    return 0

        wnd_proc_ref = WNDPROC(_wnd_proc)
        hinst = kernel32.GetModuleHandleW(None)
        cls_name = f"MultiToolDictationHUD_{os.getpid()}"

        wc = WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
        wc.lpfnWndProc = wnd_proc_ref
        wc.hInstance = hinst
        wc.lpszClassName = cls_name
        user32.RegisterClassExW(ctypes.byref(wc))

        hwnd = user32.CreateWindowExW(
            WS_EX_TOPMOST | WS_EX_TOOLWINDOW | WS_EX_LAYERED | WS_EX_NOACTIVATE,
            cls_name,
            "MultiTool Dictation HUD",
            WS_POPUP,
            0,
            0,
            self._WIDTH,
            self._HEIGHT,
            None,
            None,
            hinst,
            None,
        )
        if not hwnd:
            self._ready.set()
            return

        rgn = gdi32.CreateRoundRectRgn(0, 0, self._WIDTH + 1, self._HEIGHT + 1, 20, 20)
        if rgn:
            user32.SetWindowRgn(hwnd, rgn, True)
        user32.SetLayeredWindowAttributes(hwnd, 0, 238, LWA_ALPHA)

        with self._lock:
            self._hwnd = int(hwnd)
        self._ready.set()

        msg_struct = wintypes.MSG()
        try:
            while user32.GetMessageW(ctypes.byref(msg_struct), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg_struct))
                user32.DispatchMessageW(ctypes.byref(msg_struct))
        finally:
            with self._lock:
                self._hwnd = 0
            gdi32.DeleteObject(font_main)
            gdi32.DeleteObject(font_hint)
            try:
                user32.UnregisterClassW(cls_name, hinst)
            except Exception:
                pass
