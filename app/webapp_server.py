from __future__ import annotations

import copy
import hashlib
import hmac
import io
import json
import mimetypes
import socket
import threading
import time
import urllib.parse
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from .media_utils import load_image_pil
from .render_domain import (
    ALLOWED_REMOTE_SETTINGS,
    IMAGE_PREVIEW_EXTS,
    compute_render_eta,
    find_latest_render_file,
    sanitize_remote_scenes,
    sanitize_settings_patch,
)
from .system_utils import is_path_within_root, list_directory_blend_entries, list_windows_drives

MINIAPP_HTML_PATH = Path(__file__).resolve().parent / "web" / "miniapp.html"
_STREAM_CHUNK_SIZE = 64 * 1024
_MAX_PREVIEW_STREAM_BYTES = 120 * 1024 * 1024  # 120 MB safety cap
_TRANSCODE_PREVIEW_EXTS = {".tif", ".tiff", ".exr", ".hdr", ".tga", ".dds", ".psd"}


def validate_telegram_init_data(
    init_data: str,
    bot_token: str,
    allowed_chat_id: str,
    *,
    max_age_sec: int = 86400,
) -> tuple[bool, str]:
    raw = str(init_data or "").strip()
    token = str(bot_token or "").strip()
    expected_uid = str(allowed_chat_id or "").strip()
    if not token or not expected_uid:
        return False, "Telegram не настроен на ПК"
    if not raw:
        return False, "Открой это приложение через Telegram"

    pairs = urllib.parse.parse_qsl(raw, keep_blank_values=True)
    received_hash = ""
    check_pairs: list[tuple[str, str]] = []
    fields: dict[str, str] = {}
    for k, v in pairs:
        if k == "hash":
            received_hash = v
        else:
            check_pairs.append((k, v))
            fields[k] = v

    if not received_hash or not received_hash.isascii():
        return False, "Отсутствует или некорректна подпись Telegram"

    check_pairs.sort(key=lambda kv: kv[0])
    data_check_string = "\n".join(f"{k}={v}" for k, v in check_pairs)

    secret_key = hmac.new(b"WebAppData", token.encode("utf-8"), hashlib.sha256).digest()
    computed_hash = hmac.new(
        secret_key, data_check_string.encode("utf-8"), hashlib.sha256
    ).hexdigest()

    if not hmac.compare_digest(computed_hash.encode("ascii"), received_hash.encode("ascii")):
        return False, "Неверная подпись Telegram"

    try:
        auth_date = int(fields.get("auth_date") or "0")
    except ValueError:
        auth_date = 0
    now = int(time.time())
    if auth_date <= 0 or (now - auth_date) > max_age_sec or (auth_date - now) > 300:
        return False, "Сессия устарела. Закрой и открой Mini App заново."

    user_raw = fields.get("user") or ""
    try:
        user_obj = json.loads(user_raw)
        uid = str(user_obj.get("id", "")).strip()
    except Exception:
        uid = ""

    if not uid or uid != expected_uid:
        return False, "Доступ запрещён для этого аккаунта"

    return True, ""


class _QuietThreadingHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class MiniAppServer:
    """Local HTTP server backing the Telegram Mini App (exposed over Cloudflare Quick Tunnel)."""

    def __init__(self, api: Any) -> None:
        self._api = api
        self._lock = threading.Lock()
        self._server: _QuietThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._port: int = 0

    @property
    def port(self) -> int:
        with self._lock:
            return self._port

    @property
    def running(self) -> bool:
        with self._lock:
            return self._server is not None

    def start(self) -> int:
        with self._lock:
            if self._server is not None:
                return self._port

            api_ref = self._api

            class Handler(BaseHTTPRequestHandler):
                protocol_version = "HTTP/1.1"
                timeout = 20

                def log_message(self, format: str, *args: Any) -> None:
                    return

                def _write_common_headers(
                    self,
                    content_type: str,
                    content_length: int,
                    extra_headers: dict[str, str] | None = None,
                ) -> None:
                    self.send_header("Content-Type", content_type)
                    self.send_header("Content-Length", str(content_length))
                    self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
                    self.send_header("X-Content-Type-Options", "nosniff")
                    self.send_header("Referrer-Policy", "no-referrer")
                    self.send_header("Connection", "close")
                    if extra_headers:
                        for hk, hv in extra_headers.items():
                            self.send_header(hk, hv)
                    self.end_headers()
                    self.close_connection = True

                def _send_bytes(
                    self,
                    status: int,
                    body: bytes,
                    content_type: str,
                    extra_headers: dict[str, str] | None = None,
                    *,
                    head_only: bool = False,
                ) -> None:
                    try:
                        self.send_response(status)
                        self._write_common_headers(content_type, len(body), extra_headers)
                        if not head_only:
                            self.wfile.write(body)
                    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                        pass

                def _send_file_stream(
                    self,
                    file_path: Path,
                    content_type: str,
                    extra_headers: dict[str, str] | None = None,
                ) -> None:
                    headers_sent = False
                    try:
                        size = file_path.stat().st_size
                        if size > _MAX_PREVIEW_STREAM_BYTES:
                            self._send_json(
                                HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                                {"ok": False, "error": "Файл слишком большой для предпросмотра"},
                            )
                            return
                        with file_path.open("rb") as fh:
                            self.send_response(200)
                            self._write_common_headers(content_type, size, extra_headers)
                            headers_sent = True
                            remaining = size
                            while remaining > 0:
                                chunk = fh.read(min(_STREAM_CHUNK_SIZE, remaining))
                                if not chunk:
                                    break
                                self.wfile.write(chunk)
                                remaining -= len(chunk)
                    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                        pass
                    except OSError as exc:
                        if not headers_sent:
                            try:
                                self._send_json(500, {"ok": False, "error": str(exc)})
                            except Exception:
                                pass

                def _send_json(self, status: int, payload: Any, *, head_only: bool = False) -> None:
                    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                    self._send_bytes(
                        status,
                        body,
                        "application/json; charset=utf-8",
                        head_only=head_only,
                    )

                def _read_json_body(self) -> dict[str, Any]:
                    try:
                        length = int(self.headers.get("Content-Length") or "0")
                    except ValueError:
                        length = 0
                    if length <= 0 or length > 2 * 1024 * 1024:
                        return {}
                    try:
                        raw = self.rfile.read(length)
                        parsed = json.loads(raw.decode("utf-8", errors="replace"))
                        return parsed if isinstance(parsed, dict) else {}
                    except Exception:
                        return {}

                def _check_auth(self) -> tuple[bool, str]:
                    # Strictly require initData in header so tokens never leak into URLs / tunnel logs
                    init_data = self.headers.get("X-Telegram-Init-Data") or ""
                    s = api_ref.get_settings_snapshot()
                    return validate_telegram_init_data(
                        init_data,
                        str(s.get("telegram_bot_token") or ""),
                        str(s.get("telegram_chat_id") or ""),
                    )

                def _find_preview_file(self) -> Path | None:
                    s = api_ref.get_settings_snapshot()
                    st = api_ref.get_render_status()
                    proj = api_ref.get_active_project()
                    return find_latest_render_file(
                        st,
                        proj,
                        output_base_dir=str(s.get("output_base_dir") or ""),
                    )

                def _build_state_payload(self) -> dict[str, Any]:
                    s = api_ref.get_settings_snapshot()
                    st = api_ref.get_render_status()
                    proj = copy.deepcopy(api_ref.get_active_project())
                    projects = api_ref.get_projects_snapshot()

                    safe_settings = {k: s.get(k) for k in ALLOWED_REMOTE_SETTINGS}
                    safe_settings["telegram_projects_dir"] = str(s.get("telegram_projects_dir") or "")

                    st_out = dict(st)
                    st_out["eta_seconds"] = compute_render_eta(st)

                    latest_path = find_latest_render_file(
                        st,
                        proj,
                        output_base_dir=str(s.get("output_base_dir") or ""),
                    )
                    preview_info: dict[str, Any] = {"exists": False}
                    if latest_path is not None and latest_path.is_file():
                        try:
                            stat = latest_path.stat()
                            preview_info = {
                                "exists": True,
                                "name": latest_path.name,
                                "size_mb": round(stat.st_size / (1024 * 1024), 2),
                                "mtime": int(stat.st_mtime),
                                "mtime_str": datetime.fromtimestamp(stat.st_mtime).strftime("%d.%m %H:%M:%S"),
                                "preview_key": f"{latest_path.name}:{stat.st_mtime_ns}:{stat.st_size}",
                                "is_image": latest_path.suffix.lower() in IMAGE_PREVIEW_EXTS,
                            }
                        except OSError:
                            pass

                    projects_brief = [
                        {
                            "name": p.get("name", ""),
                            "path": p.get("path", ""),
                            "scene_count": p.get("scene_count") or len(p.get("scenes") or []),
                            "updated_at": p.get("updated_at", ""),
                        }
                        for p in projects
                    ]

                    shutdown_kind = ""
                    if hasattr(api_ref, "get_scheduled_power_kind"):
                        try:
                            shutdown_kind = str(api_ref.get_scheduled_power_kind() or "")
                        except Exception:
                            shutdown_kind = ""

                    return {
                        "ok": True,
                        "host": socket.gethostname(),
                        "inspecting": bool(api_ref.is_inspecting()),
                        "project_load_error": str(api_ref.get_last_project_load_error() or ""),
                        "shutdown_scheduled": bool(api_ref.is_shutdown_scheduled()),
                        "shutdown_kind": shutdown_kind,
                        "render_status": st_out,
                        "active_project": proj,
                        "projects": projects_brief,
                        "settings": safe_settings,
                        "latest_preview": preview_info,
                    }

                def do_OPTIONS(self) -> None:
                    self._send_bytes(
                        HTTPStatus.NO_CONTENT,
                        b"",
                        "text/plain",
                        {"Allow": "GET, HEAD, POST, OPTIONS"},
                    )

                def do_HEAD(self) -> None:
                    parsed = urllib.parse.urlparse(self.path)
                    route = parsed.path.rstrip("/") or "/"
                    if route == "/health":
                        self._send_json(200, {"ok": True, "app": "MultiTool"}, head_only=True)
                        return
                    if route in ("/", "/index.html"):
                        try:
                            size = MINIAPP_HTML_PATH.stat().st_size
                            self.send_response(200)
                            self._write_common_headers("text/html; charset=utf-8", size)
                        except OSError:
                            self._send_bytes(500, b"", "text/plain", head_only=True)
                        return
                    self._send_bytes(404, b"", "text/plain", head_only=True)

                def do_GET(self) -> None:
                    parsed = urllib.parse.urlparse(self.path)
                    route = parsed.path.rstrip("/") or "/"
                    qs = urllib.parse.parse_qs(parsed.query)

                    if route == "/" or route == "/index.html":
                        try:
                            html_bytes = MINIAPP_HTML_PATH.read_bytes()
                        except OSError:
                            self._send_bytes(500, b"miniapp.html missing", "text/plain; charset=utf-8")
                            return
                        self._send_bytes(200, html_bytes, "text/html; charset=utf-8")
                        return

                    if route == "/health":
                        self._send_json(200, {"ok": True, "app": "MultiTool"})
                        return

                    if not route.startswith("/api/"):
                        self._send_json(404, {"ok": False, "error": "Not found"})
                        return

                    ok, err = self._check_auth()
                    if not ok:
                        self._send_json(HTTPStatus.UNAUTHORIZED, {"ok": False, "error": err})
                        return

                    if route == "/api/state":
                        self._send_json(200, self._build_state_payload())
                        return

                    if route == "/api/browse":
                        s = api_ref.get_settings_snapshot()
                        allowed_root = str(s.get("telegram_projects_dir") or "").strip()
                        req_path = (qs.get("path") or [""])[0].strip()
                        if not req_path:
                            if allowed_root:
                                listing = list_directory_blend_entries(
                                    allowed_root, allowed_root=allowed_root
                                )
                                listing["mode"] = "dir"
                                self._send_json(200 if listing.get("ok") else 400, listing)
                                return
                            drives = list_windows_drives()
                            self._send_json(
                                200,
                                {
                                    "ok": True,
                                    "mode": "drives",
                                    "path": "",
                                    "parent": "",
                                    "entries": drives,
                                },
                            )
                            return
                        listing = list_directory_blend_entries(
                            req_path, allowed_root=allowed_root
                        )
                        listing["mode"] = "dir"
                        self._send_json(200 if listing.get("ok") else 400, listing)
                        return

                    if route == "/api/preview":
                        latest = self._find_preview_file()
                        if latest is None or not latest.is_file():
                            self._send_json(404, {"ok": False, "error": "Нет отрендеренных файлов"})
                            return
                        if latest.suffix.lower() in _TRANSCODE_PREVIEW_EXTS:
                            try:
                                img, _meta = load_image_pil(latest, max_side=1920)
                                buf = io.BytesIO()
                                img.save(buf, format="PNG", compress_level=3)
                                self._send_bytes(200, buf.getvalue(), "image/png")
                                return
                            except Exception:
                                pass
                        mime = mimetypes.guess_type(latest.name)[0] or "application/octet-stream"
                        self._send_file_stream(latest, mime)
                        return

                    self._send_json(404, {"ok": False, "error": "Unknown endpoint"})

                def do_POST(self) -> None:
                    parsed = urllib.parse.urlparse(self.path)
                    route = parsed.path.rstrip("/") or "/"

                    if not route.startswith("/api/"):
                        self._send_json(404, {"ok": False, "error": "Not found"})
                        return

                    ok, err = self._check_auth()
                    if not ok:
                        self._send_json(HTTPStatus.UNAUTHORIZED, {"ok": False, "error": err})
                        return

                    body = self._read_json_body()

                    if route == "/api/render/start":
                        if api_ref.is_inspecting():
                            self._send_json(409, {"ok": False, "error": "Дождись загрузки проекта"})
                            return
                        res = api_ref.start_active_render_remote()
                        self._send_json(200 if res.get("ok") else 400, res)
                        return

                    if route == "/api/render/pause":
                        res = api_ref.toggle_pause()
                        self._send_json(200 if res.get("ok") else 400, res)
                        return

                    if route == "/api/render/stop":
                        res = api_ref.stop_render()
                        self._send_json(200 if res.get("ok") else 400, res)
                        return

                    if route == "/api/project/load":
                        if api_ref.get_render_status().get("running"):
                            self._send_json(409, {"ok": False, "error": "Сначала останови текущий рендер"})
                            return
                        path = str(body.get("path") or "").strip()
                        s = api_ref.get_settings_snapshot()
                        allowed_root = str(s.get("telegram_projects_dir") or "").strip()
                        if allowed_root and not is_path_within_root(path, allowed_root):
                            self._send_json(
                                HTTPStatus.FORBIDDEN,
                                {"ok": False, "error": "Доступ ограничен выбранной папкой проектов"},
                            )
                            return
                        res = api_ref.load_blend_project(path)
                        self._send_json(200 if res.get("ok") else 400, res)
                        return

                    if route == "/api/project/reload":
                        if api_ref.get_render_status().get("running"):
                            self._send_json(409, {"ok": False, "error": "Сначала останови текущий рендер"})
                            return
                        proj = api_ref.get_active_project()
                        if not proj:
                            self._send_json(400, {"ok": False, "error": "Проект не выбран"})
                            return
                        res = api_ref.load_blend_project(proj["path"])
                        self._send_json(200 if res.get("ok") else 400, res)
                        return

                    if route == "/api/scenes/update":
                        if api_ref.get_render_status().get("running"):
                            self._send_json(409, {"ok": False, "error": "Нельзя менять сцены во время рендера"})
                            return
                        blend_path = str(body.get("blend_path") or "").strip()
                        incoming_scenes = body.get("scenes")
                        if not blend_path or not isinstance(incoming_scenes, list):
                            self._send_json(400, {"ok": False, "error": "Неверные данные сцен"})
                            return
                        proj = api_ref.get_project_by_path(blend_path)
                        if not proj:
                            self._send_json(404, {"ok": False, "error": "Проект не найден"})
                            return
                        safe_scenes = sanitize_remote_scenes(proj.get("scenes") or [], incoming_scenes)
                        if safe_scenes is None:
                            self._send_json(400, {"ok": False, "error": "Некорректный список сцен"})
                            return
                        res = api_ref.save_project_scenes(blend_path, safe_scenes, notify_ui=True)
                        self._send_json(200 if res.get("ok") else 400, res)
                        return

                    if route == "/api/settings/update":
                        clean_patch = sanitize_settings_patch(
                            body, allowed_keys=ALLOWED_REMOTE_SETTINGS
                        )
                        if not clean_patch:
                            self._send_json(400, {"ok": False, "error": "Нет допустимых настроек"})
                            return
                        api_ref.update_settings(clean_patch)
                        self._send_json(200, {"ok": True})
                        return

                    if route == "/api/preview/send_chat":
                        res = api_ref.send_latest_preview_to_telegram(notify_chat_on_error=False)
                        self._send_json(200 if res.get("ok") else 400, res)
                        return

                    if route == "/api/power":
                        action = str(body.get("action") or "").strip().lower()
                        if action == "sleep":
                            res = api_ref.put_pc_to_sleep_action(delay_sec=1.5)
                            self._send_json(200 if res.get("ok") else 400, res)
                            return
                        if action == "shutdown":
                            res = api_ref.schedule_pc_shutdown_action(30)
                            self._send_json(200 if res.get("ok") else 400, res)
                            return
                        if action == "cancel_shutdown":
                            res = api_ref.cancel_pc_shutdown_action()
                            self._send_json(200 if res.get("ok") else 400, res)
                            return
                        self._send_json(400, {"ok": False, "error": "Неизвестное действие питания"})
                        return

                    self._send_json(404, {"ok": False, "error": "Unknown endpoint"})

            srv = _QuietThreadingHTTPServer(("127.0.0.1", 0), Handler)
            port = int(srv.server_address[1])
            self._server = srv
            self._port = port
            self._thread = threading.Thread(
                target=srv.serve_forever,
                kwargs={"poll_interval": 0.4},
                daemon=True,
                name="MultiTool-MiniAppHTTP",
            )
            self._thread.start()
            return port

    def stop(self) -> None:
        with self._lock:
            srv = self._server
            th = self._thread
            self._server = None
            self._thread = None
            self._port = 0
        if srv is not None:
            try:
                srv.shutdown()
                srv.server_close()
            except Exception:
                pass
        if th is not None and th.is_alive() and th is not threading.current_thread():
            th.join(timeout=1.5)
