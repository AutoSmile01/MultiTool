from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Callable

from .config import BASE_DIR
from .render_domain import no_window_flags
from .system_utils import assign_proc_to_job, create_kill_on_close_job

BIN_DIR = BASE_DIR / "bin"
CLOUDFLARED_EXE = BIN_DIR / "cloudflared.exe"
CLOUDFLARED_VERSION = "2026.12.2"
CLOUDFLARED_URL = (
    f"https://github.com/cloudflare/cloudflared/releases/download/{CLOUDFLARED_VERSION}/"
    "cloudflared-windows-amd64.exe"
)
CLOUDFLARED_SHA256 = "6957105acaf646bd45a85f651057bde93738a7124dc41d6324f8abfe530a7264"
# Exclude Cloudflare's own API endpoint (https://api.trycloudflare.com) from quick-tunnel matches
_TRYCF_RE = re.compile(r"https://(?!api\.)([a-z0-9-]+)\.trycloudflare\.com", re.IGNORECASE)
_FATAL_TUNNEL_MARKERS = (
    "failed to sufficiently increase receive buffer",
    "failed to create new quic connection",
    "serve tunnel error",
    "connection terminated",
    "unable to establish connection",
    "failed to request quick tunnel",
)
_RATE_LIMIT_STEPS = (120.0, 300.0, 600.0, 900.0)

_BINARY_CACHE_LOCK = threading.Lock()
_BINARY_CACHE: tuple[float | None, Path | None] = (None, None)
_DOWNLOAD_LOCK = threading.Lock()


def invalidate_cloudflared_cache() -> None:
    global _BINARY_CACHE
    with _BINARY_CACHE_LOCK:
        _BINARY_CACHE = (None, None)


def find_cloudflared_binary(*, force: bool = False) -> Path | None:
    global _BINARY_CACHE
    now = time.monotonic()
    if not force:
        with _BINARY_CACHE_LOCK:
            ts, cached = _BINARY_CACHE
            if ts is not None and (now - ts) < 15.0:
                if cached is None or cached.is_file():
                    return cached

    found: Path | None = None
    try:
        if CLOUDFLARED_EXE.is_file() and CLOUDFLARED_EXE.stat().st_size > 1_000_000:
            found = CLOUDFLARED_EXE
    except OSError:
        pass
    if found is None:
        which = shutil.which("cloudflared")
        if which and Path(which).is_file():
            found = Path(which)
    if found is None:
        for candidate in (
            Path(r"C:\Program Files (x86)\cloudflared\cloudflared.exe"),
            Path(r"C:\Program Files\cloudflared\cloudflared.exe"),
        ):
            if candidate.is_file():
                found = candidate
                break

    with _BINARY_CACHE_LOCK:
        _BINARY_CACHE = (now, found)
    return found


def download_cloudflared(
    on_status: Callable[[str], None] | None = None,
    stop_event: threading.Event | None = None,
) -> dict[str, Any]:
    """Download official cloudflared-windows-amd64.exe into MultiTool/bin/cloudflared.exe."""
    with _DOWNLOAD_LOCK:
        existing = find_cloudflared_binary(force=True)
        if existing is not None:
            return {"ok": True, "path": str(existing)}

        BIN_DIR.mkdir(parents=True, exist_ok=True)
        tmp_path = BIN_DIR / f"cloudflared.{uuid.uuid4().hex[:8]}.tmp"
        if on_status:
            on_status("Скачиваю cloudflared (~35 МБ)...")
        try:
            req = urllib.request.Request(
                CLOUDFLARED_URL,
                headers={"User-Agent": "MultiTool/1.0"},
            )
            hasher = hashlib.sha256()
            with urllib.request.urlopen(req, timeout=30) as resp:
                total = int(resp.headers.get("Content-Length") or 0)
                downloaded = 0
                last_report = 0.0
                with tmp_path.open("wb") as fh:
                    while True:
                        if stop_event is not None and stop_event.is_set():
                            return {"ok": False, "cancelled": True, "error": "Загрузка отменена"}
                        chunk = resp.read(256 * 1024)
                        if not chunk:
                            break
                        fh.write(chunk)
                        hasher.update(chunk)
                        downloaded += len(chunk)
                        now = time.monotonic()
                        if on_status and total > 0 and (now - last_report) >= 0.6:
                            pct = int(min(99, round((downloaded / total) * 100)))
                            on_status(f"Скачиваю cloudflared ({pct}%)...")
                            last_report = now
            if stop_event is not None and stop_event.is_set():
                return {"ok": False, "cancelled": True, "error": "Загрузка отменена"}
            if tmp_path.stat().st_size < 1_000_000:
                return {"ok": False, "error": "Скачанный файл cloudflared повреждён"}
            if hasher.hexdigest().lower() != CLOUDFLARED_SHA256:
                return {"ok": False, "error": "Контрольная сумма SHA-256 cloudflared не совпала"}
            os.replace(tmp_path, CLOUDFLARED_EXE)
            invalidate_cloudflared_cache()
            return {"ok": True, "path": str(CLOUDFLARED_EXE)}
        except Exception as exc:
            return {"ok": False, "error": f"Не удалось скачать cloudflared: {exc}"}
        finally:
            try:
                if tmp_path.exists():
                    tmp_path.unlink(missing_ok=True)
            except Exception:
                pass


class CloudflareTunnelManager:
    """Runs a free Cloudflare Quick Tunnel (HTTPS) pointing to the local Mini App HTTP server."""

    def __init__(
        self,
        *,
        on_state_change: Callable[[dict[str, Any]], None] | None = None,
        on_url_ready: Callable[[str], None] | None = None,
    ) -> None:
        self._on_state_change = on_state_change
        self._on_url_ready = on_url_ready
        self._lock = threading.Lock()
        self._lifecycle_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._proc: subprocess.Popen[str] | None = None
        self._job_handle = create_kill_on_close_job()
        self._state: dict[str, Any] = {
            "status": "stopped",  # stopped | downloading | starting | online | error
            "url": "",
            "message": "Выключен",
            "error": "",
            "has_binary": find_cloudflared_binary() is not None,
            "mode": "quick",
        }

    def is_active_or_retrying(self) -> bool:
        with self._lock:
            return self._thread is not None and not self._stop_event.is_set()

    def get_state(self) -> dict[str, Any]:
        has_bin = find_cloudflared_binary() is not None
        with self._lock:
            st = dict(self._state)
            st["has_binary"] = has_bin
            return st

    def _set_state(
        self,
        *,
        status: str,
        url: str = "",
        message: str = "",
        error: str = "",
        expected_stop_event: threading.Event | None = None,
    ) -> None:
        has_bin = find_cloudflared_binary() is not None
        with self._lock:
            if expected_stop_event is not None and (
                expected_stop_event is not self._stop_event or expected_stop_event.is_set()
            ):
                return
            self._state.update(
                {
                    "status": status,
                    "url": url,
                    "message": message,
                    "error": error,
                    "has_binary": has_bin,
                }
            )
            snap = dict(self._state)
        if self._on_state_change:
            try:
                self._on_state_change(snap)
            except Exception:
                pass

    def start(
        self,
        local_port: int,
        *,
        tunnel_token: str = "",
        tunnel_url: str = "",
    ) -> None:
        with self._lifecycle_lock:
            self._stop_unlocked(emit_if_already_stopped=False)
            clean_token = str(tunnel_token or "").strip()
            clean_url = str(tunnel_url or "").strip().rstrip("/")
            if clean_url and not clean_url.lower().startswith("https://"):
                clean_url = ""
            with self._lock:
                self._stop_event = threading.Event()
                ev = self._stop_event
                self._state["mode"] = "named" if (clean_token and clean_url) else "quick"
                th = threading.Thread(
                    target=self._run_loop,
                    args=(int(local_port), ev, clean_token, clean_url),
                    daemon=True,
                    name="MultiTool-CloudflareTunnel",
                )
                self._thread = th
            th.start()

    def stop(self, *, emit_if_already_stopped: bool = True) -> None:
        with self._lifecycle_lock:
            self._stop_unlocked(emit_if_already_stopped=emit_if_already_stopped)

    def _stop_unlocked(self, *, emit_if_already_stopped: bool = True) -> None:
        with self._lock:
            was_stopped = self._state.get("status") == "stopped" and self._thread is None
            ev = self._stop_event
            proc = self._proc
            th = self._thread
            self._proc = None
            self._thread = None
        ev.set()
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=2.0)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        if th is not None and th.is_alive() and th is not threading.current_thread():
            th.join(timeout=2.0)
        if not was_stopped or emit_if_already_stopped:
            self._set_state(status="stopped", url="", message="Выключен", error="")

    def _run_loop(
        self,
        local_port: int,
        stop_event: threading.Event,
        tunnel_token: str = "",
        tunnel_url: str = "",
    ) -> None:
        backoff = 4.0
        rate_limit_idx = 0
        use_named = bool(tunnel_token and tunnel_url)
        while not stop_event.is_set():
            exe = find_cloudflared_binary()
            if exe is None:
                self._set_state(
                    status="downloading",
                    message="Скачиваю cloudflared...",
                    expected_stop_event=stop_event,
                )
                dl = download_cloudflared(
                    on_status=lambda msg: self._set_state(
                        status="downloading",
                        message=msg,
                        expected_stop_event=stop_event,
                    ),
                    stop_event=stop_event,
                )
                if stop_event.is_set():
                    break
                if not dl.get("ok"):
                    self._set_state(
                        status="error",
                        message="Ошибка загрузки cloudflared",
                        error=str(dl.get("error") or ""),
                        expected_stop_event=stop_event,
                    )
                    stop_event.wait(15.0)
                    continue
                exe = Path(dl["path"])

            self._set_state(
                status="starting",
                message="Поднимаю Named Tunnel..." if use_named else "Поднимаю HTTPS-туннель...",
                expected_stop_event=stop_event,
            )
            proc_env = os.environ.copy()
            if use_named:
                # Pass token via environment variable so it is never visible in process command line
                proc_env["TUNNEL_TOKEN"] = tunnel_token
                cmd = [
                    str(exe),
                    "tunnel",
                    "--no-autoupdate",
                    "--protocol",
                    "http2",
                    "run",
                ]
            else:
                cmd = [
                    str(exe),
                    "tunnel",
                    "--no-autoupdate",
                    "--protocol",
                    "http2",
                    "--url",
                    f"http://127.0.0.1:{local_port}",
                ]
            last_lines: list[str] = []
            url_found = ""
            saw_rate_limit = False
            proc: subprocess.Popen[str] | None = None
            try:
                proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    bufsize=1,
                    env=proc_env,
                    creationflags=no_window_flags(),
                )
                assign_proc_to_job(self._job_handle, proc.pid)
                with self._lock:
                    if stop_event.is_set():
                        should_abort = True
                    else:
                        self._proc = proc
                        should_abort = False
                if should_abort:
                    try:
                        proc.terminate()
                        proc.wait(timeout=1.5)
                    except Exception:
                        try:
                            proc.kill()
                        except Exception:
                            pass
                    break

                assert proc.stdout is not None
                consec_errors = 0
                for raw_line in proc.stdout:
                    if stop_event.is_set():
                        break
                    line = raw_line.strip()
                    if not line:
                        continue
                    last_lines.append(line)
                    if len(last_lines) > 12:
                        last_lines.pop(0)

                    lower = line.lower()
                    if "429" in lower or "too many requests" in lower:
                        saw_rate_limit = True

                    if not url_found:
                        if use_named:
                            if "registered tunnel connection" in lower:
                                url_found = tunnel_url
                                backoff = 4.0
                                rate_limit_idx = 0
                                consec_errors = 0
                                self._set_state(
                                    status="online",
                                    url=url_found,
                                    message="Mini App онлайн (Named Tunnel)",
                                    error="",
                                    expected_stop_event=stop_event,
                                )
                                if self._on_url_ready and not stop_event.is_set():
                                    try:
                                        self._on_url_ready(url_found)
                                    except Exception:
                                        pass
                            continue

                        # Ignore error lines that might mention cloudflare URLs
                        if " err " in f" {lower} " or lower.startswith("err "):
                            continue
                        m = _TRYCF_RE.search(line)
                        if m:
                            subdomain = m.group(1).lower()
                            # Quick tunnels use multi-word hyphenated slugs (e.g. foo-bar-baz)
                            if "-" not in subdomain or subdomain == "api":
                                continue
                            url_found = m.group(0).rstrip("/")
                            backoff = 4.0
                            rate_limit_idx = 0
                            consec_errors = 0
                            self._set_state(
                                status="online",
                                url=url_found,
                                message="Mini App онлайн",
                                error="",
                                expected_stop_event=stop_event,
                            )
                            if self._on_url_ready and not stop_event.is_set():
                                try:
                                    self._on_url_ready(url_found)
                                except Exception:
                                    pass
                    else:
                        if any(marker in lower for marker in _FATAL_TUNNEL_MARKERS):
                            consec_errors += 1
                            if consec_errors >= 3:
                                # Force restart of stuck tunnel after repeated disconnects
                                try:
                                    proc.terminate()
                                except Exception:
                                    pass
                                break
                        elif "registered tunnel connection" in lower:
                            consec_errors = 0

                proc.wait(timeout=3.0)
            except Exception as exc:
                last_lines.append(str(exc))
            finally:
                with self._lock:
                    proc_ref = self._proc
                    if proc_ref is proc:
                        self._proc = None
                if proc is not None:
                    if proc.stdout is not None:
                        try:
                            proc.stdout.close()
                        except Exception:
                            pass
                    if proc.poll() is None:
                        try:
                            proc.terminate()
                            proc.wait(timeout=2.0)
                        except Exception:
                            try:
                                proc.kill()
                            except Exception:
                                pass

            if stop_event.is_set():
                break

            err_hint = last_lines[-1] if last_lines else "Туннель завершился"
            if saw_rate_limit:
                wait_sec = _RATE_LIMIT_STEPS[min(rate_limit_idx, len(_RATE_LIMIT_STEPS) - 1)]
                rate_limit_idx += 1
                mins = int(round(wait_sec / 60.0))
                self._set_state(
                    status="error",
                    url="",
                    message=f"Лимит Cloudflare (429), повтор через {mins} мин...",
                    error="Слишком много запросов к trycloudflare.com. Используй Named Tunnel в настройках или подожди.",
                    expected_stop_event=stop_event,
                )
                stop_event.wait(wait_sec)
            else:
                self._set_state(
                    status="error",
                    url="",
                    message="Переподключение туннеля...",
                    error=err_hint[:240],
                    expected_stop_event=stop_event,
                )
                stop_event.wait(backoff)
                backoff = min(25.0, backoff + 4.0)
