"""Thread-safe global hotkey manager for Voice Transcriber and Push-to-Type Dictation.

On Windows uses Win32 RegisterHotKey (Virtual-Key codes) so hotkeys work
regardless of the active keyboard layout (EN/RU). Falls back to pynput on
non-Windows platforms.
"""
from __future__ import annotations

import os
import threading
from typing import Any, Callable

# Cyrillic QWERTY -> physical Latin key mapping for layout-independent VK lookup
_CYRILLIC_TO_LATIN: dict[str, str] = {
    "й": "q", "ц": "w", "у": "e", "к": "r", "е": "t", "н": "y", "г": "u", "ш": "i", "щ": "o", "з": "p",
    "ф": "a", "ы": "s", "в": "d", "а": "f", "п": "g", "р": "h", "о": "j", "л": "k", "д": "l",
    "я": "z", "ч": "x", "с": "c", "м": "v", "и": "b", "т": "n", "ь": "m",
    "х": "[", "ъ": "]", "ж": ";", "э": "'", "б": ",", "ю": ".", "ё": "`",
}

_WIN32_MOD_ALT = 0x0001
_WIN32_MOD_CONTROL = 0x0002
_WIN32_MOD_SHIFT = 0x0004
_WIN32_MOD_WIN = 0x0008
_WIN32_MOD_NOREPEAT = 0x4000
_WM_HOTKEY = 0x0312
_WM_QUIT = 0x0012
_WM_APP_SET_CANCEL_ESC = 0x8001
_VK_ESCAPE = 0x1B

_HOTKEY_RECORD_ID = 1
_HOTKEY_DICTATION_ID = 2
_HOTKEY_DICTATION_CANCEL_ID = 3

_WIN32_SPECIAL_VK: dict[str, int] = {
    "space": 0x20,
    "tab": 0x09,
    "enter": 0x0D,
    "return": 0x0D,
    "esc": 0x1B,
    "escape": 0x1B,
    "backspace": 0x08,
    "delete": 0x2E,
    "del": 0x2E,
    "insert": 0x2D,
    "ins": 0x2D,
    "home": 0x24,
    "end": 0x23,
    "page_up": 0x21,
    "pageup": 0x21,
    "page_down": 0x22,
    "pagedown": 0x22,
    "left": 0x25,
    "up": 0x26,
    "right": 0x27,
    "down": 0x28,
    "pause": 0x13,
    "print_screen": 0x2C,
    "`": 0xC0,
    "-": 0xBD,
    "=": 0xBB,
    "[": 0xDB,
    "]": 0xDD,
    "\\": 0xDC,
    ";": 0xBA,
    "'": 0xDE,
    ",": 0xBC,
    ".": 0xBE,
    "/": 0xBF,
    **{f"f{i}": 0x6F + i for i in range(1, 25)},
}


def _parse_win32_combo(combo: str) -> tuple[int, int] | None:
    """Parse 'Ctrl+Shift+Space' -> (modifiers, vk_code) or None."""
    parts = [p.strip().lower() for p in str(combo or "").replace(" ", "").split("+") if p.strip()]
    if not parts:
        return None
    mods = 0
    vk: int | None = None
    for p in parts:
        if p in ("ctrl", "control"):
            mods |= _WIN32_MOD_CONTROL
        elif p == "alt":
            mods |= _WIN32_MOD_ALT
        elif p == "shift":
            mods |= _WIN32_MOD_SHIFT
        elif p in ("win", "cmd", "super"):
            mods |= _WIN32_MOD_WIN
        else:
            if vk is not None:
                return None  # more than one non-modifier key
            mapped = _CYRILLIC_TO_LATIN.get(p, p)
            if mapped in _WIN32_SPECIAL_VK:
                vk = _WIN32_SPECIAL_VK[mapped]
            elif len(mapped) == 1 and "a" <= mapped <= "z":
                vk = ord(mapped.upper())
            elif len(mapped) == 1 and "0" <= mapped <= "9":
                vk = ord(mapped)
            else:
                return None
    if vk is None:
        return None
    return mods | _WIN32_MOD_NOREPEAT, vk


def normalize_combo(combo: str) -> tuple[int, int] | None:
    """Return canonical (modifiers_without_norepeat, vk_code) or None if invalid."""
    parsed = _parse_win32_combo(combo)
    if parsed is None:
        return None
    mods, vk = parsed
    return (mods & ~_WIN32_MOD_NOREPEAT), vk


def combos_collide(combo_a: str, combo_b: str) -> bool:
    """Return True if two hotkey strings resolve to the same physical key combination."""
    norm_a = normalize_combo(combo_a)
    norm_b = normalize_combo(combo_b)
    return norm_a is not None and norm_b is not None and norm_a == norm_b


def _combo_to_pynput(combo: str) -> str:
    parts = [p.strip().lower() for p in str(combo or "").replace(" ", "").split("+") if p.strip()]
    special = {
        "ctrl",
        "control",
        "alt",
        "shift",
        "cmd",
        "win",
        "super",
        "space",
        "tab",
        "enter",
        "esc",
        "escape",
        "backspace",
        "delete",
        "insert",
        "home",
        "end",
        "page_up",
        "page_down",
        "up",
        "down",
        "left",
        "right",
        *(f"f{i}" for i in range(1, 25)),
    }
    aliases = {"control": "ctrl", "win": "cmd", "super": "cmd", "escape": "esc"}
    formatted: list[str] = []
    for p in parts:
        p = aliases.get(p, p)
        p = _CYRILLIC_TO_LATIN.get(p, p)
        if p in special:
            formatted.append(f"<{p}>")
        elif len(p) == 1:
            formatted.append(p)
        else:
            formatted.append(f"<{p}>")
    return "+".join(formatted)


class _Win32HotkeyThread:
    """Background Win32 message loop owning multiple layout-independent RegisterHotKey bindings."""

    def __init__(
        self,
        bindings: dict[int, tuple[int, int, Callable[[], None]]],
        cancel_callback: Callable[[], None] | None = None,
    ) -> None:
        self._bindings = dict(bindings)
        self._cancel_callback = cancel_callback
        self._ready = threading.Event()
        self._results: dict[int, tuple[bool, str]] = {}
        self._registered_ids: set[int] = set()
        self._cancel_esc_registered = False
        self._thread_id: int = 0
        self._thread = threading.Thread(
            target=self._run, daemon=True, name="MultiTool-Win32Hotkey"
        )

    def start(self) -> dict[int, tuple[bool, str]]:
        self._thread.start()
        self._ready.wait(timeout=2.5)
        return dict(self._results)

    @staticmethod
    def _win32_apis():
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        user32.RegisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT]
        user32.RegisterHotKey.restype = wintypes.BOOL
        user32.UnregisterHotKey.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.UnregisterHotKey.restype = wintypes.BOOL
        user32.PeekMessageW.argtypes = [
            ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT, wintypes.UINT
        ]
        user32.PeekMessageW.restype = wintypes.BOOL
        user32.GetMessageW.argtypes = [
            ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT
        ]
        user32.GetMessageW.restype = ctypes.c_int
        user32.PostThreadMessageW.argtypes = [
            wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM
        ]
        user32.PostThreadMessageW.restype = wintypes.BOOL
        kernel32.GetCurrentThreadId.argtypes = []
        kernel32.GetCurrentThreadId.restype = wintypes.DWORD
        kernel32.GetLastError.argtypes = []
        kernel32.GetLastError.restype = wintypes.DWORD
        return user32, kernel32

    def set_cancel_esc(self, active: bool) -> bool:
        tid = self._thread_id
        if not tid or not self._thread.is_alive():
            return False
        try:
            user32, _ = self._win32_apis()
            return bool(
                user32.PostThreadMessageW(
                    tid, _WM_APP_SET_CANCEL_ESC, 1 if active else 0, 0
                )
            )
        except Exception:
            return False

    def _run(self) -> None:
        import ctypes
        from ctypes import wintypes

        user32, kernel32 = self._win32_apis()
        self._thread_id = int(kernel32.GetCurrentThreadId())

        # Ensure message queue exists before signalling ready
        msg = wintypes.MSG()
        user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)

        for hk_id, (mods, vk, _cb) in self._bindings.items():
            if user32.RegisterHotKey(None, hk_id, mods, vk):
                self._registered_ids.add(hk_id)
                self._results[hk_id] = (True, "")
            else:
                err_code = int(ctypes.get_last_error() or kernel32.GetLastError())
                if err_code == 1409:  # ERROR_HOTKEY_ALREADY_REGISTERED
                    err_msg = "Комбинация уже занята другим приложением"
                else:
                    err_msg = f"Windows отклонил регистрацию (код {err_code})"
                self._results[hk_id] = (False, err_msg)

        self._ready.set()
        if not self._registered_ids:
            return

        try:
            while True:
                res = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if res <= 0:
                    break
                if msg.message == _WM_APP_SET_CANCEL_ESC:
                    want_esc = bool(msg.wParam)
                    if want_esc and not self._cancel_esc_registered:
                        if user32.RegisterHotKey(
                            None, _HOTKEY_DICTATION_CANCEL_ID, _WIN32_MOD_NOREPEAT, _VK_ESCAPE
                        ):
                            self._cancel_esc_registered = True
                    elif not want_esc and self._cancel_esc_registered:
                        try:
                            user32.UnregisterHotKey(None, _HOTKEY_DICTATION_CANCEL_ID)
                        except Exception:
                            pass
                        self._cancel_esc_registered = False
                elif msg.message == _WM_HOTKEY:
                    hk_id = int(msg.wParam)
                    target_cb: Callable[[], None] | None = None
                    if hk_id == _HOTKEY_DICTATION_CANCEL_ID:
                        target_cb = self._cancel_callback
                    elif hk_id in self._bindings:
                        target_cb = self._bindings[hk_id][2]
                    if target_cb is not None:
                        def _invoke(fn: Callable[[], None] = target_cb) -> None:
                            try:
                                fn()
                            except Exception:
                                pass

                        threading.Thread(
                            target=_invoke,
                            daemon=True,
                            name=f"MultiTool-HotkeyCB-{hk_id}",
                        ).start()
        finally:
            if self._cancel_esc_registered:
                try:
                    user32.UnregisterHotKey(None, _HOTKEY_DICTATION_CANCEL_ID)
                except Exception:
                    pass
                self._cancel_esc_registered = False
            for hk_id in list(self._registered_ids):
                try:
                    user32.UnregisterHotKey(None, hk_id)
                except Exception:
                    pass
            self._registered_ids.clear()

    def stop(self) -> None:
        tid = self._thread_id
        if tid:
            try:
                user32, _ = self._win32_apis()
                user32.PostThreadMessageW(tid, _WM_QUIT, 0, 0)
            except Exception:
                pass
        if self._thread.is_alive():
            try:
                self._thread.join(timeout=1.5)
            except Exception:
                pass


class HotkeyManager:
    def __init__(
        self,
        callback: Callable[[], None],
        *,
        dictation_callback: Callable[[], None] | None = None,
        dictation_cancel_callback: Callable[[], None] | None = None,
    ) -> None:
        self._callback = callback
        self._dictation_callback = dictation_callback
        self._dictation_cancel_callback = dictation_cancel_callback
        self._listener: Any = None
        self._lock = threading.Lock()
        self._last_error: str = ""
        self._record_cfg: tuple[bool, str] = (False, "ctrl+alt+r")
        self._dictation_cfg: tuple[bool, str] = (False, "ctrl+alt+space")

    @property
    def last_error(self) -> str:
        with self._lock:
            return self._last_error

    def configure(self, enabled: bool, combo: str) -> dict[str, Any]:
        """Backward-compatible single-hotkey configuration for regular recording."""
        with self._lock:
            dict_en, dict_combo = self._dictation_cfg
        res = self.configure_all(
            record_enabled=enabled,
            record_combo=combo,
            dictation_enabled=dict_en,
            dictation_combo=dict_combo,
        )
        rec_res = res.get("record") or {}
        if not rec_res.get("ok", True):
            return {
                "ok": False,
                "enabled": False,
                "error": rec_res.get("error") or res.get("error") or "Некорректный хоткей",
            }
        return {"ok": True, "enabled": bool(enabled), "combo": str(combo or "").strip()}

    def configure_all(
        self,
        *,
        record_enabled: bool,
        record_combo: str,
        dictation_enabled: bool,
        dictation_combo: str,
    ) -> dict[str, Any]:
        old_listener = None
        with self._lock:
            old_listener = self._listener
            self._listener = None
        if old_listener is not None:
            try:
                old_listener.stop()
            except Exception:
                pass

        with self._lock:
            self._last_error = ""
            rec_en = bool(record_enabled)
            rec_combo = str(record_combo or "").strip()
            dict_en = bool(dictation_enabled) and self._dictation_callback is not None
            dict_combo = str(dictation_combo or "").strip()

            self._record_cfg = (rec_en, rec_combo)
            self._dictation_cfg = (dict_en, dict_combo)

            rec_status: dict[str, Any] = {"ok": True, "enabled": False}
            dict_status: dict[str, Any] = {"ok": True, "enabled": False}
            errors: list[str] = []

            if rec_en and dict_en and combos_collide(rec_combo, dict_combo):
                err = "Комбинации клавиш для записи и диктовки совпадают. Задай разные хоткеи."
                self._last_error = err
                return {
                    "ok": False,
                    "collision": True,
                    "error": err,
                    "record": {"ok": False, "enabled": False, "error": err},
                    "dictation": {"ok": False, "enabled": False, "error": err},
                }

            if not rec_en and not dict_en:
                return {"ok": True, "record": rec_status, "dictation": dict_status, "error": ""}

            if os.name == "nt":
                bindings: dict[int, tuple[int, int, Callable[[], None]]] = {}
                if rec_en:
                    if not rec_combo:
                        rec_status = {"ok": False, "enabled": False, "error": "Укажи комбинацию клавиш для глобального хоткея"}
                        errors.append(rec_status["error"])
                    else:
                        parsed = _parse_win32_combo(rec_combo)
                        if parsed is None:
                            rec_status = {"ok": False, "enabled": False, "error": f"Некорректная комбинация клавиш: {rec_combo}"}
                            errors.append(rec_status["error"])
                        else:
                            bindings[_HOTKEY_RECORD_ID] = (parsed[0], parsed[1], self._callback)

                if dict_en and self._dictation_callback is not None:
                    if not dict_combo:
                        dict_status = {"ok": False, "enabled": False, "error": "Укажи комбинацию клавиш для диктовки"}
                        errors.append(dict_status["error"])
                    else:
                        parsed_d = _parse_win32_combo(dict_combo)
                        if parsed_d is None:
                            dict_status = {"ok": False, "enabled": False, "error": f"Некорректная комбинация диктовки: {dict_combo}"}
                            errors.append(dict_status["error"])
                        else:
                            bindings[_HOTKEY_DICTATION_ID] = (
                                parsed_d[0],
                                parsed_d[1],
                                self._dictation_callback,
                            )

                if bindings:
                    listener = _Win32HotkeyThread(
                        bindings, cancel_callback=self._dictation_cancel_callback
                    )
                    reg_results = listener.start()
                    any_ok = False
                    if _HOTKEY_RECORD_ID in reg_results:
                        ok_r, err_r = reg_results[_HOTKEY_RECORD_ID]
                        if ok_r:
                            any_ok = True
                            rec_status = {"ok": True, "enabled": True, "combo": rec_combo}
                        else:
                            msg = f"Не удалось зарегистрировать хоткей ({rec_combo}): {err_r}"
                            rec_status = {"ok": False, "enabled": False, "error": msg}
                            errors.append(msg)
                    if _HOTKEY_DICTATION_ID in reg_results:
                        ok_d, err_d = reg_results[_HOTKEY_DICTATION_ID]
                        if ok_d:
                            any_ok = True
                            dict_status = {"ok": True, "enabled": True, "combo": dict_combo}
                        else:
                            msg = f"Не удалось зарегистрировать хоткей диктовки ({dict_combo}): {err_d}"
                            dict_status = {"ok": False, "enabled": False, "error": msg}
                            errors.append(msg)
                    if any_ok:
                        self._listener = listener

                self._last_error = "; ".join(errors)
                return {
                    "ok": len(errors) == 0,
                    "record": rec_status,
                    "dictation": dict_status,
                    "error": self._last_error,
                }

            # Non-Windows fallback via pynput
            try:
                from pynput import keyboard

                mapping: dict[str, Callable[[], None]] = {}
                if rec_en and rec_combo:
                    pc = _combo_to_pynput(rec_combo)
                    if pc:
                        mapping[pc] = self._callback
                        rec_status = {"ok": True, "enabled": True, "combo": rec_combo}
                if dict_en and dict_combo and self._dictation_callback is not None:
                    pd = _combo_to_pynput(dict_combo)
                    if pd:
                        mapping[pd] = self._dictation_callback
                        dict_status = {"ok": True, "enabled": True, "combo": dict_combo}
                if mapping:
                    self._listener = keyboard.GlobalHotKeys(mapping)
                    self._listener.daemon = True
                    self._listener.start()
                return {"ok": True, "record": rec_status, "dictation": dict_status, "error": ""}
            except Exception as exc:
                self._listener = None
                self._last_error = f"Не удалось зарегистрировать хоткей: {exc}"
                return {
                    "ok": False,
                    "record": {"ok": False, "enabled": False, "error": self._last_error},
                    "dictation": {"ok": False, "enabled": False, "error": self._last_error},
                    "error": self._last_error,
                }

    def set_dictation_cancel_active(self, active: bool) -> bool:
        """Temporarily register/unregister global Esc hotkey while dictation is recording."""
        with self._lock:
            listener = self._listener
        if isinstance(listener, _Win32HotkeyThread):
            return listener.set_cancel_esc(bool(active))
        return False

    def _stop_unlocked(self) -> None:
        if self._listener is not None:
            try:
                self._listener.stop()
            except Exception:
                pass
            self._listener = None

    def stop(self) -> None:
        with self._lock:
            listener = self._listener
            self._listener = None
        if listener is not None:
            try:
                listener.stop()
            except Exception:
                pass
