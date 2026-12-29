from __future__ import annotations

import ctypes
import os
import secrets
import socket
import subprocess
import threading
from pathlib import Path
from typing import Any, Callable

from .config import BASE_DIR, DATA_DIR, _iter_local_drive_roots, write_text_atomic
from .render_domain import no_window_flags

AUTOSTART_REG_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
AUTOSTART_VALUE_NAME = "MultiTool"
INSTANCE_MUTEX_NAME = "Local\\MaxP_MultiTool_SingleInstance_v1"
INSTANCE_PORT_FILE = DATA_DIR / "instance.port"


class SingleInstanceGuard:
    """Ensures only one MultiTool instance runs at a time and wakes the existing window."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._mutex_handle: Any = None
        self._server_sock: socket.socket | None = None
        self._stop_event = threading.Event()
        self._on_show: Callable[[], None] | None = None
        self._is_primary = False
        self._wake_token = secrets.token_hex(12)

    def acquire(self) -> bool:
        if os.name == "nt":
            try:
                kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
                kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
                kernel32.CreateMutexW.restype = ctypes.c_void_p
                kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
                kernel32.CloseHandle.restype = ctypes.c_bool

                ctypes.set_last_error(0)
                handle = kernel32.CreateMutexW(None, False, INSTANCE_MUTEX_NAME)
                last_err = ctypes.get_last_error()
                ERROR_ALREADY_EXISTS = 183
                if handle and last_err == ERROR_ALREADY_EXISTS:
                    kernel32.CloseHandle(handle)
                    self._is_primary = False
                    return False
                self._mutex_handle = handle
                self._is_primary = True
                return True
            except Exception:
                self._is_primary = True
                return True
        self._is_primary = True
        return True

    def notify_existing(self, command: str = "SHOW") -> bool:
        try:
            if not INSTANCE_PORT_FILE.is_file():
                return False
            raw = INSTANCE_PORT_FILE.read_text(encoding="utf-8").strip()
            parts = raw.split(":", 1)
            port = int(parts[0])
            token = parts[1].strip() if len(parts) > 1 else ""
            if not (1 <= port <= 65535):
                return False
            payload = f"{token} {command}".strip() if token else command
            with socket.create_connection(("127.0.0.1", port), timeout=1.5) as sock:
                sock.sendall(payload.encode("utf-8"))
            return True
        except Exception:
            return False

    def set_on_show(self, on_show: Callable[[], None]) -> None:
        with self._lock:
            self._on_show = on_show

    def start_listener(self, on_show: Callable[[], None]) -> None:
        with self._lock:
            if not self._is_primary or self._server_sock is not None:
                self._on_show = on_show
                return
            self._on_show = on_show
            try:
                srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                srv.bind(("127.0.0.1", 0))
                srv.listen(5)
                srv.settimeout(0.5)
                port = srv.getsockname()[1]
                DATA_DIR.mkdir(parents=True, exist_ok=True)
                write_text_atomic(INSTANCE_PORT_FILE, f"{port}:{self._wake_token}")
                self._server_sock = srv
            except Exception:
                return

        def _loop() -> None:
            while not self._stop_event.is_set():
                with self._lock:
                    srv_ref = self._server_sock
                if srv_ref is None:
                    break
                try:
                    conn, _ = srv_ref.accept()
                except socket.timeout:
                    continue
                except OSError:
                    break
                try:
                    with conn:
                        conn.settimeout(1.0)
                        data = conn.recv(128).decode("utf-8", errors="ignore").strip()
                        parts = data.split(None, 1)
                        if len(parts) == 2 and parts[0] == self._wake_token and parts[1].upper() == "SHOW":
                            with self._lock:
                                cb = self._on_show
                            if cb is not None:
                                cb()
                except Exception:
                    pass

        threading.Thread(target=_loop, daemon=True, name="MultiTool-WakeListener").start()

    def release(self) -> None:
        self._stop_event.set()
        with self._lock:
            srv = self._server_sock
            self._server_sock = None
            handle = self._mutex_handle
            self._mutex_handle = None
        if srv is not None:
            try:
                srv.close()
            except Exception:
                pass
        try:
            if self._is_primary and INSTANCE_PORT_FILE.exists():
                INSTANCE_PORT_FILE.unlink(missing_ok=True)
        except Exception:
            pass
        if handle and os.name == "nt":
            try:
                kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
                kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
                kernel32.CloseHandle.restype = ctypes.c_bool
                kernel32.CloseHandle(handle)
            except Exception:
                pass


def build_autostart_command(*, minimized: bool = False) -> str:
    exe_path = BASE_DIR / "MultiTool.exe"
    extra = " --autostart --minimized" if minimized else " --autostart"
    if exe_path.is_file():
        return f'"{exe_path}"{extra}'
    pythonw = BASE_DIR / ".venv" / "Scripts" / "pythonw.exe"
    if pythonw.is_file():
        # Set working directory explicitly because Windows Run key executes from System32
        return f'cmd.exe /c cd /d "{BASE_DIR}" && start "" "{pythonw}" -m app.main{extra}'
    raise FileNotFoundError("Не найден MultiTool.exe или локальное окружение .venv")


def _autostart_command_matches_base_dir(val_str: str, base_dir: Path | None = None) -> bool:
    """Verify a Windows Run registry command targets this exact MultiTool directory."""
    raw = str(val_str or "").strip()
    if not raw:
        return False
    target_root = (base_dir or BASE_DIR).resolve()
    import re as _re

    candidates: list[str] = []
    # Extract all quoted tokens and the first unquoted token (handles both `"C:\...\MultiTool.exe" --minimized`
    # and `cmd.exe /c cd /d "C:\..." && start "" "C:\...\.venv\Scripts\pythonw.exe" ...`)
    for m in _re.finditer(r'"([^"]+)"', raw):
        tok = m.group(1).strip()
        if tok:
            candidates.append(tok)
    if not candidates:
        first_tok = raw.split()[0].strip()
        if first_tok:
            candidates.append(first_tok)

    for tok in candidates:
        if is_unc_path(tok):
            continue
        try:
            p = Path(tok).resolve()
        except OSError:
            continue
        if p == target_root or target_root in p.parents:
            return True
    return False


def get_autostart_command() -> str:
    if os.name != "nt":
        return ""
    try:
        import winreg

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, AUTOSTART_REG_PATH, 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, AUTOSTART_VALUE_NAME)
            return str(val or "").strip()
    except Exception:
        return ""


def is_autostart_enabled() -> bool:
    if os.name != "nt":
        return False
    val = get_autostart_command()
    return _autostart_command_matches_base_dir(val) if val else False


def set_autostart(enabled: bool, *, minimized: bool = False) -> dict[str, Any]:
    if os.name != "nt":
        return {"ok": False, "error": "Автозагрузка поддерживается только на Windows"}
    try:
        import winreg

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, AUTOSTART_REG_PATH, 0, winreg.KEY_SET_VALUE
        ) as key:
            if enabled:
                cmd = build_autostart_command(minimized=minimized)
                winreg.SetValueEx(key, AUTOSTART_VALUE_NAME, 0, winreg.REG_SZ, cmd)
                return {"ok": True, "enabled": True, "command": cmd}
            try:
                winreg.DeleteValue(key, AUTOSTART_VALUE_NAME)
            except FileNotFoundError:
                pass
            return {"ok": True, "enabled": False}
    except Exception as exc:
        return {"ok": False, "error": f"Не удалось изменить автозагрузку: {exc}"}


def _oem_encoding() -> str:
    return "oem" if os.name == "nt" else "utf-8"


def schedule_pc_shutdown(delay_sec: int = 30) -> dict[str, Any]:
    if os.name != "nt":
        return {"ok": False, "error": "Поддерживается только на Windows"}
    delay = max(5, min(86400, int(delay_sec)))
    try:
        proc = subprocess.run(
            ["shutdown", "/s", "/t", str(delay), "/c", "MultiTool: выключение ПК"],
            capture_output=True,
            text=True,
            encoding=_oem_encoding(),
            errors="replace",
            creationflags=no_window_flags(),
            timeout=10,
        )
        if proc.returncode == 0:
            return {"ok": True, "delay_sec": delay}
        msg = (proc.stderr or proc.stdout or f"Код {proc.returncode}").strip()
        return {"ok": False, "error": msg}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def schedule_pc_restart(delay_sec: int = 30) -> dict[str, Any]:
    if os.name != "nt":
        return {"ok": False, "error": "Поддерживается только на Windows"}
    delay = max(5, min(86400, int(delay_sec)))
    try:
        proc = subprocess.run(
            ["shutdown", "/r", "/t", str(delay), "/c", "MultiTool: перезагрузка ПК"],
            capture_output=True,
            text=True,
            encoding=_oem_encoding(),
            errors="replace",
            creationflags=no_window_flags(),
            timeout=10,
        )
        if proc.returncode == 0:
            return {"ok": True, "delay_sec": delay}
        msg = (proc.stderr or proc.stdout or f"Код {proc.returncode}").strip()
        return {"ok": False, "error": msg}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def cancel_pc_shutdown() -> dict[str, Any]:
    if os.name != "nt":
        return {"ok": False, "error": "Поддерживается только на Windows"}
    try:
        proc = subprocess.run(
            ["shutdown", "/a"],
            capture_output=True,
            text=True,
            encoding=_oem_encoding(),
            errors="replace",
            creationflags=no_window_flags(),
            timeout=10,
        )
        if proc.returncode == 0:
            return {"ok": True}
        msg = (proc.stderr or proc.stdout or "Выключение не было запланировано").strip()
        return {"ok": False, "error": msg}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def put_pc_to_sleep() -> dict[str, Any]:
    if os.name != "nt":
        return {"ok": False, "error": "Поддерживается только на Windows"}
    try:
        powrprof = ctypes.WinDLL("powrprof", use_last_error=True)
        powrprof.SetSuspendState.argtypes = [ctypes.c_ubyte, ctypes.c_ubyte, ctypes.c_ubyte]
        powrprof.SetSuspendState.restype = ctypes.c_ubyte
        # SetSuspendState(bHibernate=0, bForce=0, bWakeupEventsDisabled=0)
        res = powrprof.SetSuspendState(0, 0, 0)
        if res:
            return {"ok": True}
        err = ctypes.get_last_error()
        return {"ok": False, "error": f"Windows отклонила переход в сон (код {err})"}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def list_windows_drives() -> list[dict[str, str]]:
    drives: list[dict[str, str]] = []
    for root in _iter_local_drive_roots():
        root_str = str(root)
        drives.append({"name": root_str, "path": root_str, "type": "drive"})
    return drives


def create_kill_on_close_job() -> Any:
    """Create a 64-bit-safe Windows Job Object so child processes die if MultiTool exits or crashes."""
    if os.name != "nt":
        return None
    try:
        from ctypes import Structure, byref, c_bool, c_size_t, c_uint32, c_uint64, c_void_p, c_wchar_p, sizeof

        class IO_COUNTERS(Structure):
            _fields_ = [
                (name, c_uint64)
                for name in (
                    "ReadOperationCount",
                    "WriteOperationCount",
                    "OtherOperationCount",
                    "ReadTransferCount",
                    "WriteTransferCount",
                    "OtherTransferCount",
                )
            ]

        class JOBOBJECT_BASIC_LIMIT_INFORMATION(Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", c_uint64),
                ("PerJobUserTimeLimit", c_uint64),
                ("LimitFlags", c_uint32),
                ("MinimumWorkingSetSize", c_size_t),
                ("MaximumWorkingSetSize", c_size_t),
                ("ActiveProcessLimit", c_uint32),
                ("Affinity", c_size_t),
                ("PriorityClass", c_uint32),
                ("SchedulingClass", c_uint32),
            ]

        class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(Structure):
            _fields_ = [
                ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
                ("IoInfo", IO_COUNTERS),
                ("ProcessMemoryLimit", c_size_t),
                ("JobMemoryLimit", c_size_t),
                ("PeakProcessMemoryUsed", c_size_t),
                ("PeakJobMemoryUsed", c_size_t),
            ]

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateJobObjectW.argtypes = [c_void_p, c_wchar_p]
        kernel32.CreateJobObjectW.restype = c_void_p
        kernel32.SetInformationJobObject.argtypes = [c_void_p, c_uint32, c_void_p, c_uint32]
        kernel32.SetInformationJobObject.restype = c_bool
        kernel32.CloseHandle.argtypes = [c_void_p]
        kernel32.CloseHandle.restype = c_bool

        hjob = kernel32.CreateJobObjectW(None, None)
        if not hjob:
            return None
        info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
        JobObjectExtendedLimitInformation = 9
        info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        ok = kernel32.SetInformationJobObject(
            c_void_p(hjob), JobObjectExtendedLimitInformation, byref(info), sizeof(info)
        )
        if not ok:
            kernel32.CloseHandle(c_void_p(hjob))
            return None
        return hjob
    except Exception:
        return None


def assign_proc_to_job(hjob: Any, pid: int) -> bool:
    """Assign a child process PID to a Windows Job Object using explicit 64-bit ctypes signatures."""
    if os.name != "nt" or not hjob or not pid:
        return False
    try:
        from ctypes import c_bool, c_uint32, c_void_p

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [c_uint32, c_bool, c_uint32]
        kernel32.OpenProcess.restype = c_void_p
        kernel32.AssignProcessToJobObject.argtypes = [c_void_p, c_void_p]
        kernel32.AssignProcessToJobObject.restype = c_bool
        kernel32.CloseHandle.argtypes = [c_void_p]
        kernel32.CloseHandle.restype = c_bool

        PROCESS_SET_QUOTA = 0x0100
        PROCESS_TERMINATE = 0x0001
        hproc = kernel32.OpenProcess(PROCESS_SET_QUOTA | PROCESS_TERMINATE, False, int(pid))
        if not hproc:
            return False
        try:
            return bool(kernel32.AssignProcessToJobObject(c_void_p(hjob), c_void_p(hproc)))
        finally:
            kernel32.CloseHandle(c_void_p(hproc))
    except Exception:
        return False


def is_unc_path(path: str | Path) -> bool:
    raw = str(path or "").strip()
    if raw.startswith("\\\\") or raw.startswith("//"):
        return True
    try:
        return Path(raw).drive.startswith("\\\\")
    except Exception:
        return False


def is_path_within_root(path: str | Path, allowed_root: str | Path) -> bool:
    """Return True if path resolves inside allowed_root (or if allowed_root is empty)."""
    root_str = str(allowed_root or "").strip()
    if not root_str:
        return True
    if is_unc_path(path) and not is_unc_path(root_str):
        return False
    try:
        root = Path(root_str).resolve()
        if not root.is_dir():
            return False
        target = Path(path).resolve()
        target.relative_to(root)
        return True
    except Exception:
        return False


def list_directory_blend_entries(
    directory: str,
    *,
    allowed_root: str = "",
) -> dict[str, Any]:
    """Return sorted subdirectories and .blend files inside directory."""
    raw_dir = str(directory or "").strip()
    if is_unc_path(raw_dir):
        return {"ok": False, "error": "Сетевые UNC-пути запрещены", "entries": []}

    root_guard: Path | None = None
    allowed_str = str(allowed_root or "").strip()
    if allowed_str:
        if is_unc_path(allowed_str):
            return {"ok": False, "error": "Сетевые UNC-пути запрещены", "entries": []}
        try:
            cand = Path(allowed_str).resolve()
        except Exception:
            return {"ok": False, "error": "Некорректная папка проектов в настройках Telegram", "entries": []}
        if not cand.is_dir():
            return {"ok": False, "error": "Выбранная папка проектов не найдена на ПК", "entries": []}
        root_guard = cand

    try:
        target = Path(raw_dir).resolve()
    except Exception:
        return {"ok": False, "error": "Некорректный путь к папке", "entries": []}

    if root_guard is not None and not is_path_within_root(target, root_guard):
        return {"ok": False, "error": "Доступ ограничен выбранной папкой проектов", "entries": []}

    if not target.exists() or not target.is_dir():
        return {"ok": False, "error": f"Папка не найдена: {target.name or directory}", "entries": []}

    dirs: list[dict[str, Any]] = []
    files: list[dict[str, Any]] = []
    try:
        for entry in target.iterdir():
            name = entry.name
            if name.startswith("$") or name in ("System Volume Information", "Recovery"):
                continue
            try:
                if entry.is_dir():
                    dirs.append({"name": name, "path": str(entry), "type": "dir"})
                elif entry.is_file() and entry.suffix.lower() == ".blend":
                    size_mb = round(entry.stat().st_size / (1024 * 1024), 1)
                    files.append(
                        {
                            "name": name,
                            "path": str(entry),
                            "type": "blend",
                            "size_mb": size_mb,
                        }
                    )
            except (PermissionError, OSError):
                continue
    except PermissionError:
        return {"ok": False, "error": "Нет доступа к папке", "entries": []}
    except Exception as exc:
        return {"ok": False, "error": str(exc), "entries": []}

    dirs.sort(key=lambda item: item["name"].lower())
    files.sort(key=lambda item: item["name"].lower())

    parent = ""
    if target.parent != target:
        if root_guard is None or target != root_guard:
            parent = str(target.parent)
    return {
        "ok": True,
        "path": str(target),
        "parent": parent,
        "entries": dirs + files,
    }
