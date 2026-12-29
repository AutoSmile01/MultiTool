from __future__ import annotations

import json
import queue
import re
import shutil
import socket
import threading
import time
import uuid
from collections import OrderedDict
from datetime import datetime
from pathlib import Path
from typing import Any

from .config import (
    DATA_DIR,
    RECORDINGS_DIR,
    UPSCALE_PREVIEW_DIR,
    sanitize_filename,
    write_json_atomic,
    write_text_atomic,
)
from .media_utils import IMAGE_EXTENSIONS
from .render_domain import (
    AFTER_FINISH_LABELS,
    DENOISER_LABELS,
    DEVICE_LABELS,
    ENGINE_LABELS,
    FORMAT_LABELS,
    IMAGE_PREVIEW_EXTS,
    compute_render_eta,
    find_latest_render_file,
    format_duration_ru,
)
from .services.transcriber_service import MEDIA_EXTENSIONS
from .system_utils import is_path_within_root, is_unc_path, list_directory_blend_entries, list_windows_drives
from .telegram_notifier import (
    MAX_TG_DOWNLOAD_BYTES,
    abort_active_updates_request,
    answer_callback_query,
    delete_telegram_message,
    download_telegram_file,
    edit_telegram_message,
    escape_html,
    get_telegram_file,
    get_telegram_updates,
    reset_chat_menu_button,
    send_telegram_document,
    send_telegram_message,
    send_telegram_photo,
    set_telegram_commands,
    split_telegram_chunks,
)

TG_STATE_FILE = DATA_DIR / "tg_state.json"

MAX_PHOTO_BYTES = 10 * 1024 * 1024
MAX_DOC_BYTES = 49 * 1024 * 1024
_TG_NATIVE_PHOTO_EXTS = {".png", ".jpg", ".jpeg", ".webp"}

ENGINE_CYCLE = ["keep", "CYCLES", "EEVEE"]
DEVICE_CYCLE = ["keep", "GPU", "CPU"]
DENOISER_CYCLE = ["AUTO", "OPTIX", "OPENIMAGEDENOISE"]
FORMAT_CYCLE = ["keep", "PNG", "JPEG", "OPEN_EXR", "FFMPEG_MP4"]

TG_UPSCALE_MODEL_LABELS = {
    "auto": "Авто",
    "kandinsky_sr2_w4a8": "Kandinsky SR 2.0",
    "4x_ultrasharp": "4x-UltraSharp",
    "realesrgan_x4_anime": "RealESRGAN Art",
}
TG_UPSCALE_FACE_LABELS = {
    "none": "Выкл",
    "codeformer": "CodeFormer",
    "gfpgan_v14": "GFPGAN v1.4",
}
TG_UPSCALE_FMT_CYCLE = ["PNG", "JPEG", "WEBP"]
TG_UPSCALE_RENDER_CYCLE = ["ask", "defer", "cpu"]
_IMAGE_MIME_TO_EXT = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/webp": ".webp",
    "image/bmp": ".bmp",
    "image/tiff": ".tif",
    "image/x-tga": ".tga",
}


def parse_upscale_caption_modifiers(caption: str) -> dict[str, Any]:
    """Parse one-shot modifiers from a Telegram image caption (2x, 4x, ultra, art, kandinsky, jpg, webp, face, seamless)."""
    tokens = {
        tok.strip(".,!?;:/#").lower()
        for tok in str(caption or "").split()
        if tok.strip()
    }
    scale_mode: str | None = None
    if tokens & {"2x", "2х", "x2", "х2"}:
        scale_mode = "2x"
    elif tokens & {"4x", "4х", "x4", "х4"}:
        scale_mode = "4x"
    elif tokens & {"1x", "1х", "x1", "х1"}:
        scale_mode = "1x"

    model_id: str | None = None
    if tokens & {"kandinsky", "ksr", "sr", "кандинский"}:
        model_id = "kandinsky_sr2_w4a8"
    elif tokens & {"ultra", "ultrasharp", "3d", "tex", "texture", "ультра"}:
        model_id = "4x_ultrasharp"
    elif tokens & {"art", "anime", "2d", "арт", "аниме"}:
        model_id = "realesrgan_x4_anime"

    out_format: str | None = None
    if "png" in tokens:
        out_format = "PNG"
    elif tokens & {"jpg", "jpeg"}:
        out_format = "JPEG"
    elif "webp" in tokens:
        out_format = "WEBP"

    face_restore: str | None = None
    if "codeformer" in tokens:
        face_restore = "codeformer"
    elif "gfpgan" in tokens:
        face_restore = "gfpgan_v14"
    elif tokens & {"face", "faces", "лица", "лицо"}:
        face_restore = "auto"
    elif tokens & {"noface", "nofaces"}:
        face_restore = "none"

    seamless: bool = bool(tokens & {"seamless", "tile", "тайл", "бесшовный"})
    return {
        "scale_mode": scale_mode,
        "model_id": model_id,
        "out_format": out_format,
        "face_restore": face_restore,
        "seamless": seamless,
    }


def _progress_bar(done: int, total: int, width: int = 10) -> str:
    if total <= 0:
        return "░" * width
    ratio = max(0.0, min(1.0, done / total))
    filled = int(round(ratio * width))
    return "█" * filled + "░" * (width - filled)


def _short_label(text: str, max_len: int = 32) -> str:
    s = str(text or "")
    if len(s) <= max_len:
        return s
    return s[: max_len - 1] + "…"


def parse_whisper_caption_modifiers(caption: str) -> dict[str, Any]:
    """Parse one-shot modifiers from a Telegram media caption (en, ru, srt, speakers)."""
    tokens = {
        tok.strip(".,!?;:/#").lower()
        for tok in str(caption or "").split()
        if tok.strip()
    }
    lang: str | None = None
    if "en" in tokens or "eng" in tokens:
        lang = "en"
    elif "ru" in tokens or "rus" in tokens:
        lang = "ru"
    reply_mode: str | None = "srt" if "srt" in tokens else None
    diarize: bool | None = True if ({"speakers", "speaker", "спикеры", "diarize"} & tokens) else None
    return {"language": lang, "reply_mode": reply_mode, "diarize": diarize}


def _format_mmss(seconds: float) -> str:
    total = max(0, int(round(seconds or 0)))
    m, s = divmod(total, 60)
    return f"{m:02d}:{s:02d}"


class TelegramRemoteBot:
    """Interactive Telegram bot remote control for MultiTool Blender Render Queue."""

    def __init__(self, api: Any) -> None:
        self._api = api
        self._lock = threading.RLock()
        self._lifecycle_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._token = ""
        self._chat_id = ""
        self._running = False
        self._connected = False
        self._last_error = ""
        self._panel_message_id, self._panel_chat_id = self._load_panel_state()
        self._pending_input: dict[str, Any] | None = None
        self._loading_notice_msg_id: int | None = None
        self._startup_notified = False

        # LRU path token registry keeping callback_data under 64 bytes (drives never evicted)
        self._path_tokens: OrderedDict[str, str] = OrderedDict()
        self._path_to_token: dict[str, str] = {}
        self._pinned_tokens: set[str] = set()
        self._token_counter = 0

        # Pocket Whisper queue & caches (F-02)
        self._whisper_queue: queue.Queue[dict[str, Any] | None] = queue.Queue(maxsize=20)
        self._whisper_worker: threading.Thread | None = None
        self._whisper_deferred: list[dict[str, Any]] = []
        self._whisper_pending: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self._whisper_cache: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self._whisper_active_count = 0

        # Telegram Image Upscale queue & caches
        self._upscale_queue: queue.Queue[dict[str, Any] | None] = queue.Queue(maxsize=20)
        self._upscale_worker: threading.Thread | None = None
        self._upscale_deferred: list[dict[str, Any]] = []
        self._upscale_pending: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self._upscale_cache: OrderedDict[str, dict[str, Any]] = OrderedDict()
        self._upscale_active_count = 0

    def get_state(self) -> dict[str, Any]:
        with self._lock:
            return {
                "running": self._running,
                "connected": self._connected,
                "last_error": self._last_error,
            }

    def build_queue_done_keyboard(
        self, *, has_completed: bool, will_shutdown: bool
    ) -> dict[str, Any]:
        rows: list[list[dict[str, str]]] = []
        if will_shutdown:
            pkind = ""
            if hasattr(self._api, "get_scheduled_power_kind"):
                try:
                    pkind = str(self._api.get_scheduled_power_kind() or "")
                except Exception:
                    pkind = ""
            cancel_lbl = (
                "🛑 Отменить сон ПК"
                if pkind == "sleep"
                else ("🛑 Отменить перезагрузку ПК" if pkind == "restart" else "🛑 Отменить выключение ПК")
            )
            rows.append([{"text": cancel_lbl, "callback_data": "pow:shut_cancel"}])
        # Use m:open_main so tapping "Пульт" under a render report never overwrites the report
        row_btns = [{"text": "🏠 Пульт", "callback_data": "m:open_main"}]
        if has_completed:
            row_btns.insert(0, {"text": "🖼 Последний кадр", "callback_data": "r:preview"})
        rows.append(row_btns)
        return {"inline_keyboard": rows}

    def build_test_keyboard(self) -> dict[str, Any]:
        return {
            "inline_keyboard": [
                [{"text": "🎛 Открыть пульт в чате", "callback_data": "m:open_main"}]
            ]
        }

    def configure(
        self,
        *,
        enabled: bool,
        remote_enabled: bool,
        token: str,
        chat_id: str,
        notify_startup: bool = False,
    ) -> None:
        clean_token = str(token or "").strip()
        clean_chat = str(chat_id or "").strip()
        should_run = bool(enabled and remote_enabled and clean_token and clean_chat)

        with self._lifecycle_lock:
            with self._lock:
                same_config = (
                    self._running == should_run
                    and self._token == clean_token
                    and self._chat_id == clean_chat
                )
                if same_config:
                    return

            self._stop_unlocked()
            if not should_run:
                return

            with self._lock:
                if self._panel_chat_id and self._panel_chat_id != clean_chat:
                    self._panel_message_id = None
                    self._panel_chat_id = clean_chat
                self._token = clean_token
                self._chat_id = clean_chat
                self._stop_event = threading.Event()
                ev = self._stop_event
                self._running = True
                self._connected = False
                self._last_error = ""
                if notify_startup:
                    self._startup_notified = False
                th = threading.Thread(
                    target=self._poll_loop,
                    args=(clean_token, clean_chat, ev, notify_startup),
                    daemon=True,
                    name="MultiTool-TelegramBot",
                )
                self._thread = th
                wq = queue.Queue(maxsize=20)
                self._whisper_queue = wq
                wth = threading.Thread(
                    target=self._tg_whisper_worker_loop,
                    args=(ev, wq),
                    daemon=True,
                    name="MultiTool-TgWhisperQueue",
                )
                self._whisper_worker = wth
                uq = queue.Queue(maxsize=20)
                self._upscale_queue = uq
                uth = threading.Thread(
                    target=self._tg_upscale_worker_loop,
                    args=(ev, uq),
                    daemon=True,
                    name="MultiTool-TgUpscaleQueue",
                )
                self._upscale_worker = uth
            th.start()
            wth.start()
            uth.start()

    def stop(self) -> None:
        with self._lifecycle_lock:
            self._stop_unlocked()

    def _stop_unlocked(self) -> None:
        with self._lock:
            ev = self._stop_event
            th = self._thread
            wth = self._whisper_worker
            wq = self._whisper_queue
            uth = self._upscale_worker
            uq = self._upscale_queue
            self._running = False
            self._connected = False
            self._last_error = ""
            self._pending_input = None
            self._thread = None
            self._whisper_worker = None
            self._upscale_worker = None
            self._whisper_deferred.clear()
            self._upscale_deferred.clear()
        ev.set()
        try:
            wq.put_nowait(None)
        except Exception:
            pass
        try:
            uq.put_nowait(None)
        except Exception:
            pass
        abort_active_updates_request()
        if th is not None and th.is_alive() and th is not threading.current_thread():
            th.join(timeout=2.5)
        if wth is not None and wth.is_alive() and wth is not threading.current_thread():
            wth.join(timeout=2.0)
        if uth is not None and uth.is_alive() and uth is not threading.current_thread():
            uth.join(timeout=2.0)

    def _register_path(self, path_str: str, *, pin: bool = False) -> str:
        norm = str(path_str)
        with self._lock:
            existing = self._path_to_token.get(norm)
            if existing:
                self._path_tokens.move_to_end(existing)
                if pin:
                    self._pinned_tokens.add(existing)
                return existing
            if len(self._path_tokens) >= 800:
                removed = 0
                for tok in list(self._path_tokens.keys()):
                    if tok in self._pinned_tokens:
                        continue
                    old_path = self._path_tokens.pop(tok, None)
                    if old_path is not None:
                        self._path_to_token.pop(old_path, None)
                    removed += 1
                    if removed >= 200:
                        break
            self._token_counter += 1
            tok = str(self._token_counter)
            self._path_tokens[tok] = norm
            self._path_to_token[norm] = tok
            if pin:
                self._pinned_tokens.add(tok)
            return tok

    def _resolve_path(self, tok: str) -> str | None:
        with self._lock:
            val = self._path_tokens.get(str(tok))
            if val is not None:
                self._path_tokens.move_to_end(str(tok))
            return val

    # ------------------------------------------------------------------
    # Lifecycle / Polling Loop
    # ------------------------------------------------------------------
    def _poll_loop(
        self,
        token: str,
        chat_id: str,
        stop_event: threading.Event,
        notify_startup: bool,
    ) -> None:
        commands_registered = False
        offset: int | None = None
        flushed_backlog = False
        backoff = 3.0

        while not stop_event.is_set():
            if not flushed_backlog:
                init_res = get_telegram_updates(token, offset=-1, timeout=0, limit=5)
                if stop_event.is_set():
                    break
                if not init_res.get("ok"):
                    err = str(init_res.get("error") or "")
                    with self._lock:
                        if stop_event is self._stop_event and not stop_event.is_set():
                            self._connected = False
                            self._last_error = err
                    self._emit_bot_status()
                    stop_event.wait(backoff)
                    backoff = min(15.0, backoff + 2.0)
                    continue

                updates = init_res.get("result") or []
                if updates:
                    offset = int(updates[-1]["update_id"]) + 1
                flushed_backlog = True
                backoff = 3.0
                with self._lock:
                    if stop_event is self._stop_event and not stop_event.is_set():
                        self._connected = True
                        self._last_error = ""
                self._emit_bot_status()

                if not commands_registered and not stop_event.is_set():
                    cmd_res = set_telegram_commands(
                        token,
                        [
                            {"command": "panel", "description": "Открыть пульт управления"},
                            {"command": "status", "description": "Статус рендера"},
                            {"command": "preview", "description": "Последний отрендеренный кадр"},
                            {"command": "projects", "description": "Выбрать .blend проект"},
                            {"command": "scenes", "description": "Сцены и кадры"},
                            {"command": "settings", "description": "Настройки рендера"},
                            {"command": "whisper", "description": "Карманный Whisper (голосовые)"},
                            {"command": "upscale", "description": "Апскейл картинок (настройки)"},
                            {"command": "show", "description": "Показать окно MultiTool на ПК"},
                            {"command": "power", "description": "Питание ПК"},
                            {"command": "help", "description": "Справка по командам"},
                        ],
                    )
                    if cmd_res.get("ok"):
                        reset_chat_menu_button(token, chat_id)
                        commands_registered = True

                if notify_startup and not self._startup_notified and not stop_event.is_set():
                    if self._send_startup_panel(token, chat_id):
                        self._startup_notified = True

            if stop_event.is_set():
                break

            res = get_telegram_updates(token, offset=offset, timeout=12, limit=30)
            if stop_event.is_set():
                break

            if not res.get("ok"):
                err = str(res.get("error") or "")
                code = res.get("status_code")
                retry_after = int(res.get("retry_after") or 0)
                with self._lock:
                    if stop_event is self._stop_event and not stop_event.is_set():
                        self._connected = False
                        self._last_error = err
                self._emit_bot_status()
                if code == 429 and retry_after > 0:
                    wait_sec = max(backoff, float(retry_after) + 1.0)
                elif code in (401, 404, 409):
                    wait_sec = 8.0
                else:
                    wait_sec = backoff
                stop_event.wait(wait_sec)
                backoff = min(20.0, backoff + 2.0)
                continue

            backoff = 3.0
            reconnected = False
            with self._lock:
                if stop_event is self._stop_event and not self._connected:
                    self._connected = True
                    self._last_error = ""
                    reconnected = True
            if reconnected:
                self._emit_bot_status()

            for upd in res.get("result") or []:
                uid = upd.get("update_id")
                if uid is not None:
                    offset = int(uid) + 1
                if stop_event.is_set():
                    break
                try:
                    self._handle_update(token, chat_id, upd)
                except Exception:
                    continue

    def _emit_bot_status(self) -> None:
        try:
            self._api._emit("telegram_bot_status", self.get_state(), target="all")
        except Exception:
            pass

    @staticmethod
    def _load_panel_state() -> tuple[int | None, str]:
        try:
            if TG_STATE_FILE.is_file():
                data = json.loads(TG_STATE_FILE.read_text(encoding="utf-8"))
                mid = data.get("panel_message_id")
                cid = str(data.get("chat_id") or "").strip()
                if isinstance(mid, int) and mid > 0:
                    return mid, cid
        except Exception:
            pass
        return None, ""

    def _save_panel_message_id(self, message_id: int | None) -> None:
        with self._lock:
            self._panel_message_id = message_id
            cid = self._chat_id
            self._panel_chat_id = cid
        try:
            write_json_atomic(
                TG_STATE_FILE, {"panel_message_id": message_id, "chat_id": cid}
            )
        except Exception:
            pass

    def _send_startup_panel(self, token: str, chat_id: str) -> bool:
        host = socket.gethostname()
        now_str = datetime.now().strftime("%H:%M")
        header = (
            f"🟢 <b>MultiTool запущен</b> ({escape_html(host)}, {now_str})\n"
            "ПК в сети и готов к удалённому управлению.\n\n"
        )
        text, markup = self._render_main_screen(prefix=header)
        return self._send_new_panel(token, chat_id, text, markup) is not None

    # ------------------------------------------------------------------
    # Notifications from RenderService
    # ------------------------------------------------------------------
    def on_project_loaded(self, project: dict[str, Any]) -> None:
        with self._lock:
            token = self._token
            chat_id = self._chat_id
            msg_id = self._loading_notice_msg_id
            self._loading_notice_msg_id = None
        if not token or not chat_id or not msg_id:
            return
        text, markup = self._render_scenes_screen(
            page=0,
            banner=f"✅ Проект загружен: <code>{escape_html(project.get('name', ''))}</code>\n\n",
        )
        edit_telegram_message(token, chat_id, msg_id, text, reply_markup=markup, parse_mode="HTML")

    def on_project_load_error(self, error: str) -> None:
        with self._lock:
            token = self._token
            chat_id = self._chat_id
            msg_id = self._loading_notice_msg_id
            self._loading_notice_msg_id = None
        if not token or not chat_id or not msg_id:
            return
        text, markup = self._render_projects_screen(
            page=0,
            banner=f"❌ Ошибка загрузки: {escape_html(error)}\n\n",
        )
        edit_telegram_message(token, chat_id, msg_id, text, reply_markup=markup, parse_mode="HTML")

    # ------------------------------------------------------------------
    # Update Dispatch
    # ------------------------------------------------------------------
    def _handle_update(self, token: str, allowed_chat_id: str, upd: dict[str, Any]) -> None:
        if "callback_query" in upd:
            cq = upd["callback_query"] or {}
            msg = cq.get("message") or {}
            chat = msg.get("chat") or {}
            if str(chat.get("id", "")) != allowed_chat_id:
                return
            self._handle_callback(token, allowed_chat_id, cq)
            return

        msg = upd.get("message") or {}
        chat = msg.get("chat") or {}
        if str(chat.get("id", "")) != allowed_chat_id:
            return
        # Ignore stale messages older than 10 minutes (by msg.date, never forward_date)
        msg_date = msg.get("date")
        if isinstance(msg_date, (int, float)) and (time.time() - float(msg_date)) > 600:
            return
        if self._extract_media_info(msg) is not None:
            self._handle_media_message(token, allowed_chat_id, msg)
            return
        if self._extract_image_info(msg) is not None:
            self._handle_image_message(token, allowed_chat_id, msg)
            return
        text = str(msg.get("text") or "").strip()
        if not text:
            return
        self._handle_text_message(token, allowed_chat_id, text)

    def _send_new_panel(
        self, token: str, chat_id: str, text: str, markup: dict[str, Any]
    ) -> int | None:
        with self._lock:
            old_id = self._panel_message_id
        if old_id:
            try:
                delete_telegram_message(token, chat_id, old_id)
            except Exception:
                pass
        res = send_telegram_message(token, chat_id, text, reply_markup=markup, parse_mode="HTML")
        if res.get("ok") and isinstance(res.get("result"), dict):
            new_id = res["result"].get("message_id")
            if isinstance(new_id, int):
                self._save_panel_message_id(new_id)
                return new_id
        return None

    def _edit_or_send_panel(
        self,
        token: str,
        chat_id: str,
        message_id: int | None,
        text: str,
        markup: dict[str, Any],
    ) -> int | None:
        if message_id:
            res = edit_telegram_message(
                token, chat_id, message_id, text, reply_markup=markup, parse_mode="HTML"
            )
            if res.get("ok"):
                with self._lock:
                    cur_panel = self._panel_message_id
                if cur_panel != message_id:
                    self._save_panel_message_id(int(message_id))
                return int(message_id)
        return self._send_new_panel(token, chat_id, text, markup)

    def _begin_project_load_from_panel(
        self,
        token: str,
        chat_id: str,
        msg_id: int | None,
        blend_path: str,
        display_name: str,
    ) -> dict[str, Any]:
        """Update panel to loading state BEFORE starting background inspect thread (prevents race)."""
        target_msg_id = self._edit_or_send_panel(
            token,
            chat_id,
            msg_id,
            f"⏳ Читаю сцены из <code>{escape_html(display_name)}</code>...",
            {"inline_keyboard": [[{"text": "🏠 Пульт", "callback_data": "m:main"}]]},
        )
        with self._lock:
            self._loading_notice_msg_id = target_msg_id
        res = self._api.load_blend_project(blend_path)
        if not res.get("ok"):
            with self._lock:
                self._loading_notice_msg_id = None
            err = str(res.get("error") or "Не удалось открыть файл")
            body, markup = self._render_projects_screen(0, banner=f"❌ {escape_html(err)}\n\n")
            self._edit_or_send_panel(token, chat_id, target_msg_id, body, markup)
        return res

    # ------------------------------------------------------------------
    # Text Commands & Free-Text Prompts
    # ------------------------------------------------------------------
    def _handle_text_message(self, token: str, chat_id: str, text: str) -> None:
        lower = text.lower().strip()
        cmd = lower.split()[0].split("@")[0] if lower.startswith("/") else ""

        if cmd in ("/start", "/panel", "/status"):
            self._pending_input = None
            body, markup = self._render_main_screen()
            self._send_new_panel(token, chat_id, body, markup)
            return

        if cmd == "/preview":
            self._pending_input = None
            threading.Thread(
                target=self.send_latest_preview,
                args=(token, chat_id),
                daemon=True,
                name="MultiTool-TGPreviewSend",
            ).start()
            return

        if cmd == "/projects":
            self._pending_input = None
            body, markup = self._render_projects_screen(0)
            self._send_new_panel(token, chat_id, body, markup)
            return

        if cmd == "/scenes":
            self._pending_input = None
            body, markup = self._render_scenes_screen(0)
            self._send_new_panel(token, chat_id, body, markup)
            return

        if cmd == "/settings":
            self._pending_input = None
            body, markup = self._render_settings_screen()
            self._send_new_panel(token, chat_id, body, markup)
            return

        if cmd == "/power":
            self._pending_input = None
            body, markup = self._render_power_screen()
            self._send_new_panel(token, chat_id, body, markup)
            return

        if cmd == "/whisper":
            self._pending_input = None
            body, markup = self._render_whisper_screen()
            self._send_new_panel(token, chat_id, body, markup)
            return

        if cmd == "/upscale":
            self._pending_input = None
            body, markup = self._render_upscale_screen()
            self._send_new_panel(token, chat_id, body, markup)
            return

        if cmd == "/show":
            self._pending_input = None
            res = self._api.show_main_window() if hasattr(self._api, "show_main_window") else {"ok": False}
            if res.get("ok"):
                send_telegram_message(token, chat_id, "🖥 Окно MultiTool открыто на экране ПК.")
            else:
                send_telegram_message(
                    token,
                    chat_id,
                    f"❌ Не удалось открыть окно: {res.get('error') or 'окно недоступно'}",
                )
            return

        if cmd == "/help":
            self._pending_input = None
            help_text = (
                "<b>Пульт MultiTool (Blender Render Queue + Whisper + Апскейл)</b>\n\n"
                "/panel - открыть главный пульт\n"
                "/status - проверить статус рендера\n"
                "/preview - прислать последний отрендеренный кадр\n"
                "/projects - выбрать .blend из недавних или с диска\n"
                "/scenes - включить/выключить сцены и кадры\n"
                "/settings - настройки рендера (сэмплы, движок, формат)\n"
                "/whisper - настройки карманного Whisper\n"
                "/upscale - настройки апскейла картинок\n"
                "/show - показать окно MultiTool на экране ПК\n"
                "/power - сон и выключение ПК\n\n"
                "Отправь картинку (фото или файлом до 20 МБ), чтобы получить апскейл файлом без сжатия. "
                "В подписи можно указать: <code>2x</code>, <code>4x</code>, <code>kandinsky</code>, <code>ultra</code>, <code>art</code>, <code>jpg</code>, <code>webp</code>, <code>face</code>, <code>seamless</code>.\n\n"
                "Перешли голосовое, кружок, аудио или видео (до 20 МБ) для расшифровки. "
                "В подписи можно указать: <code>ru</code>, <code>en</code>, <code>srt</code>, <code>speakers</code>."
            )
            send_telegram_message(
                token,
                chat_id,
                help_text,
                reply_markup={"inline_keyboard": [[{"text": "🏠 Пульт", "callback_data": "m:open_main"}]]},
                parse_mode="HTML",
            )
            return

        # Pending custom text input (samples or frame range) with 300s expiry
        pending = self._pending_input
        if pending:
            pending_ts = float(pending.get("ts") or 0.0)
            if pending_ts > 0.0 and (time.monotonic() - pending_ts) > 300.0:
                self._pending_input = None
                pending = None
        if pending:
            ptype = pending.get("type")
            if ptype == "samples":
                stripped = text.strip()
                if not re.fullmatch(r"\d{1,5}", stripped):
                    send_telegram_message(
                        token,
                        chat_id,
                        "Введи только целое число сэмплов (от 1 до 16384, например: 256) или нажми Отмена.",
                    )
                    return
                val = max(1, min(16384, int(stripped)))
                self._pending_input = None
                self._api.update_settings({"samples": val, "override_render_settings": True})
                body, markup = self._render_settings_screen(
                    banner=f"✅ Сэмплы установлены: <b>{val}</b>\n\n"
                )
                self._send_new_panel(token, chat_id, body, markup)
                return

            if ptype == "frames":
                if self._api.get_render_status().get("running"):
                    self._pending_input = None
                    send_telegram_message(token, chat_id, "Нельзя менять кадры во время идущего рендера.")
                    return
                cleaned = (
                    text.replace("..", "-")
                    .replace("\u2014", "-")
                    .replace("–", "-")
                    .replace("−", "-")
                    .strip()
                )
                m = re.match(r"^(-?\d+)(?:\s*[-,\s]\s*(-?\d+))?(?:\s*[:/]\s*(\d+))?$", cleaned)
                if not m:
                    send_telegram_message(
                        token,
                        chat_id,
                        "Неверный формат. Пришли диапазон вроде <code>1-120</code>, <code>10-250:2</code> (с шагом) или один кадр <code>45</code>.",
                        parse_mode="HTML",
                    )
                    return
                f_start = max(-1_000_000, min(1_000_000, int(m.group(1))))
                f_end = (
                    max(-1_000_000, min(1_000_000, int(m.group(2))))
                    if m.group(2) is not None
                    else f_start
                )
                if f_end < f_start:
                    f_start, f_end = f_end, f_start
                f_step = max(1, min(1000, int(m.group(3)))) if m.group(3) is not None else 1

                proj = self._get_active_project()
                expected_blend = str(pending.get("blend_path") or "").lower()
                sc_idx = int(pending.get("scene_index", -1))
                sc_page = int(pending.get("page", 0))
                self._pending_input = None
                if (
                    proj
                    and str(proj.get("path") or "").lower() == expected_blend
                    and 0 <= sc_idx < len(proj.get("scenes") or [])
                ):
                    scenes = [dict(s) for s in proj["scenes"]]
                    scenes[sc_idx]["frame_start"] = f_start
                    scenes[sc_idx]["frame_end"] = f_end
                    scenes[sc_idx]["frame_step"] = f_step
                    self._api.save_project_scenes(proj["path"], scenes, notify_ui=True)
                    sc_name = scenes[sc_idx].get("name", "")
                    body, markup = self._render_scenes_screen(
                        sc_page,
                        banner=f"✅ Кадры для <b>{escape_html(sc_name)}</b>: <code>{f_start}..{f_end}</code> (шаг {f_step})\n\n",
                    )
                    self._send_new_panel(token, chat_id, body, markup)
                else:
                    body, markup = self._render_main_screen(
                        prefix="⚠️ Активный проект изменился, кадры не обновлены.\n\n"
                    )
                    self._send_new_panel(token, chat_id, body, markup)
                return

        # Direct .blend path pasted in chat (check UNC & allowed_root BEFORE touching filesystem)
        stripped_path = text.strip().strip('"').strip("'")
        if stripped_path.lower().endswith(".blend"):
            if is_unc_path(stripped_path):
                send_telegram_message(
                    token, chat_id, "❌ Сетевые пути (UNC) не поддерживаются."
                )
                return
            allowed_root = str(
                self._api.get_settings_snapshot().get("telegram_projects_dir") or ""
            ).strip()
            if allowed_root and not is_path_within_root(stripped_path, allowed_root):
                send_telegram_message(
                    token, chat_id, "❌ Доступ ограничен выбранной папкой проектов."
                )
                return
            if Path(stripped_path).is_file():
                if self._api.get_render_status().get("running"):
                    send_telegram_message(token, chat_id, "❌ Сначала останови текущий рендер.")
                    return
                self._begin_project_load_from_panel(
                    token, chat_id, None, stripped_path, Path(stripped_path).name
                )
                return

        # Fallback: show main panel
        body, markup = self._render_main_screen()
        self._send_new_panel(token, chat_id, body, markup)

    # ------------------------------------------------------------------
    # Callback Button Handlers
    # ------------------------------------------------------------------
    def _handle_callback(self, token: str, chat_id: str, cq: dict[str, Any]) -> None:
        cq_id = str(cq.get("id") or "")
        data = str(cq.get("data") or "")
        msg = cq.get("message") or {}
        msg_id = msg.get("message_id")
        is_media_msg = bool(msg.get("photo") or msg.get("document") or msg.get("video"))

        parts = data.split(":")
        group = parts[0] if parts else ""
        action = parts[1] if len(parts) > 1 else ""

        # Clear any stale text-input prompt when user clicks another inline button
        if not (group == "sc" and action == "fr_cancel"):
            self._pending_input = None

        # Dedicated open-panel callback from photo previews / reports / /help / upscale docs:
        # never deletes the photo/file or overwrites the render summary report!
        if group == "m" and action == "open_main":
            self._pending_input = None
            answer_callback_query(token, cq_id)
            body, markup = self._render_main_screen()
            self._send_new_panel(token, chat_id, body, markup)
            return

        if group == "m" and action == "open_upscale":
            self._pending_input = None
            answer_callback_query(token, cq_id)
            body, markup = self._render_upscale_screen()
            self._send_new_panel(token, chat_id, body, markup)
            return

        # Only bind panel_message_id when clicking inside a real text panel (not media or non-panel messages)
        is_panel_cb = not (
            (group == "tw" and action not in ("tog_en", "tog_diar", "tog_hist"))
            or (group == "tu" and action not in ("tog_en", "cyc_mod", "cyc_sc", "cyc_fmt", "cyc_face", "cyc_ren"))
            or (group == "r" and action == "preview")
            or (group == "pow" and action == "shut_cancel")
        )
        effective_msg_id: int | None = None
        if msg_id and not is_media_msg:
            effective_msg_id = int(msg_id)
            if is_panel_cb:
                with self._lock:
                    if self._panel_message_id is None:
                        self._panel_message_id = effective_msg_id

        if group == "m":
            self._pending_input = None
            answer_callback_query(token, cq_id)
            if action == "main":
                body, markup = self._render_main_screen()
                self._edit_or_send_panel(token, chat_id, effective_msg_id, body, markup)
            elif action == "proj":
                page = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
                body, markup = self._render_projects_screen(page)
                self._edit_or_send_panel(token, chat_id, effective_msg_id, body, markup)
            elif action == "scenes":
                page = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
                body, markup = self._render_scenes_screen(page)
                self._edit_or_send_panel(token, chat_id, effective_msg_id, body, markup)
            elif action == "cfg":
                body, markup = self._render_settings_screen()
                self._edit_or_send_panel(token, chat_id, effective_msg_id, body, markup)
            elif action == "smp":
                body, markup = self._render_samples_screen()
                self._edit_or_send_panel(token, chat_id, effective_msg_id, body, markup)
            elif action == "res":
                body, markup = self._render_resolution_screen()
                self._edit_or_send_panel(token, chat_id, effective_msg_id, body, markup)
            elif action == "pow":
                body, markup = self._render_power_screen()
                self._edit_or_send_panel(token, chat_id, effective_msg_id, body, markup)
            elif action == "whisp":
                body, markup = self._render_whisper_screen()
                self._edit_or_send_panel(token, chat_id, effective_msg_id, body, markup)
            elif action == "upscale":
                body, markup = self._render_upscale_screen()
                self._edit_or_send_panel(token, chat_id, effective_msg_id, body, markup)
            return

        # Pocket Whisper callbacks (F-02)
        if group == "tw":
            self._handle_whisper_callback(token, chat_id, cq_id, effective_msg_id, action, parts)
            return

        # Telegram Image Upscale callbacks
        if group == "tu":
            self._handle_upscale_callback(token, chat_id, cq_id, effective_msg_id, action, parts)
            return

        # Render control actions
        if group == "r":
            if action == "start":
                if self._api.is_inspecting():
                    answer_callback_query(token, cq_id, "Дождись загрузки проекта", show_alert=True)
                    return
                res = self._api.start_active_render_remote()
                if res.get("ok"):
                    answer_callback_query(token, cq_id, "Рендер запущен")
                    body, markup = self._render_main_screen(prefix="🚀 <b>Рендер запущен</b>\n\n")
                else:
                    err = str(res.get("error") or "Не удалось запустить")
                    answer_callback_query(token, cq_id, err, show_alert=True)
                    body, markup = self._render_main_screen()
                self._edit_or_send_panel(token, chat_id, effective_msg_id, body, markup)
                return

            if action == "pause":
                res = self._api.toggle_pause()
                if res.get("ok"):
                    paused = bool(res.get("paused") or res.get("pause_requested"))
                    toast = "Пауза после текущего кадра" if paused else "Рендер продолжен"
                    answer_callback_query(token, cq_id, toast)
                else:
                    answer_callback_query(
                        token, cq_id, str(res.get("error") or "Рендер не запущен"), show_alert=bool(res.get("error"))
                    )
                body, markup = self._render_main_screen()
                self._edit_or_send_panel(token, chat_id, effective_msg_id, body, markup)
                return

            if action == "stop_ask":
                answer_callback_query(token, cq_id)
                body = (
                    "⏹ <b>Остановить текущий рендер?</b>\n"
                    "Уже сохранённые кадры останутся на диске, текущий кадр прервётся."
                )
                markup = {
                    "inline_keyboard": [
                        [
                            {"text": "Да, остановить", "callback_data": "r:stop_ok"},
                            {"text": "Отмена", "callback_data": "m:main"},
                        ]
                    ]
                }
                self._edit_or_send_panel(token, chat_id, effective_msg_id, body, markup)
                return

            if action == "stop_ok":
                self._api.stop_render()
                answer_callback_query(token, cq_id, "Останавливаю рендер...")
                body, markup = self._render_main_screen(
                    prefix="⏹ <b>Запрошена остановка рендера</b>\n\n"
                )
                self._edit_or_send_panel(token, chat_id, effective_msg_id, body, markup)
                return

            if action == "reload":
                proj = self._get_active_project()
                if not proj:
                    answer_callback_query(token, cq_id, "Проект не выбран", show_alert=True)
                    return
                if self._api.get_render_status().get("running"):
                    answer_callback_query(token, cq_id, "Сначала останови рендер", show_alert=True)
                    return
                answer_callback_query(token, cq_id, "Перечитываю .blend...")
                self._begin_project_load_from_panel(
                    token, chat_id, effective_msg_id, proj["path"], proj["name"]
                )
                return

            if action == "preview":
                answer_callback_query(token, cq_id, "Ищу последний кадр...")
                threading.Thread(
                    target=self.send_latest_preview,
                    args=(token, chat_id),
                    daemon=True,
                    name="MultiTool-TGPreviewSend",
                ).start()
                return

        # Recent projects selection (bound by path token, not brittle list index)
        if group == "p" and action == "load":
            tok = parts[2] if len(parts) > 2 else ""
            if self._api.get_render_status().get("running"):
                answer_callback_query(token, cq_id, "Сначала останови текущий рендер", show_alert=True)
                return
            path_str = self._resolve_path(tok)
            if not path_str:
                answer_callback_query(token, cq_id, "Список устарел, обновляю...")
                body, markup = self._render_projects_screen(0)
                self._edit_or_send_panel(token, chat_id, effective_msg_id, body, markup)
                return
            allowed_root = str(
                self._api.get_settings_snapshot().get("telegram_projects_dir") or ""
            ).strip()
            if allowed_root and not is_path_within_root(path_str, allowed_root):
                answer_callback_query(
                    token, cq_id, "Доступ ограничен выбранной папкой проектов", show_alert=True
                )
                return
            answer_callback_query(token, cq_id, f"Открываю {Path(path_str).name}...")
            self._begin_project_load_from_panel(
                token, chat_id, effective_msg_id, path_str, Path(path_str).name
            )
            return

        # Disk browser
        if group == "b":
            allowed_root = str(
                self._api.get_settings_snapshot().get("telegram_projects_dir") or ""
            ).strip()
            if action == "root":
                answer_callback_query(token, cq_id)
                if allowed_root:
                    body, markup = self._render_browse_dir(allowed_root, 0)
                else:
                    body, markup = self._render_drives_screen()
                self._edit_or_send_panel(token, chat_id, effective_msg_id, body, markup)
                return

            if action == "drives":
                answer_callback_query(token, cq_id)
                if allowed_root:
                    body, markup = self._render_browse_dir(allowed_root, 0)
                else:
                    body, markup = self._render_drives_screen()
                self._edit_or_send_panel(token, chat_id, effective_msg_id, body, markup)
                return

            if action == "dir":
                tok = parts[2] if len(parts) > 2 else ""
                page = int(parts[3]) if len(parts) > 3 and parts[3].isdigit() else 0
                path_str = self._resolve_path(tok)
                if not path_str:
                    if allowed_root:
                        answer_callback_query(token, cq_id, "Список устарел, открываю папку проектов")
                        body, markup = self._render_browse_dir(allowed_root, 0)
                    else:
                        answer_callback_query(token, cq_id, "Список устарел, открываю диски")
                        body, markup = self._render_drives_screen()
                else:
                    answer_callback_query(token, cq_id)
                    body, markup = self._render_browse_dir(path_str, page)
                self._edit_or_send_panel(token, chat_id, effective_msg_id, body, markup)
                return

            if action == "open":
                tok = parts[2] if len(parts) > 2 else ""
                path_str = self._resolve_path(tok)
                if not path_str:
                    answer_callback_query(
                        token, cq_id, "Список устарел, открой папку заново", show_alert=True
                    )
                    return
                if allowed_root and not is_path_within_root(path_str, allowed_root):
                    answer_callback_query(
                        token, cq_id, "Доступ ограничен выбранной папкой проектов", show_alert=True
                    )
                    return
                if self._api.get_render_status().get("running"):
                    answer_callback_query(
                        token, cq_id, "Сначала останови текущий рендер", show_alert=True
                    )
                    return
                answer_callback_query(token, cq_id, "Открываю .blend...")
                self._begin_project_load_from_panel(
                    token, chat_id, effective_msg_id, path_str, Path(path_str).name
                )
                return

        # Scene queue toggles & frame ranges
        if group == "sc":
            if action == "fr_cancel":
                sc_page = int((self._pending_input or {}).get("page", 0))
                self._pending_input = None
                answer_callback_query(token, cq_id, "Отменено")
                body, markup = self._render_scenes_screen(sc_page)
                self._edit_or_send_panel(token, chat_id, effective_msg_id, body, markup)
                return

            if self._api.get_render_status().get("running"):
                answer_callback_query(
                    token, cq_id, "Нельзя менять сцены во время рендера", show_alert=True
                )
                return

            proj = self._get_active_project()
            if not proj or not proj.get("scenes"):
                answer_callback_query(token, cq_id, "Проект не выбран", show_alert=True)
                return

            scenes = [dict(s) for s in proj["scenes"]]
            if action == "tog":
                idx = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else -1
                page = int(parts[3]) if len(parts) > 3 and parts[3].isdigit() else 0
                if 0 <= idx < len(scenes):
                    scenes[idx]["enabled"] = not bool(scenes[idx].get("enabled"))
                    self._api.save_project_scenes(proj["path"], scenes, notify_ui=True)
                    answer_callback_query(token, cq_id)
                else:
                    answer_callback_query(token, cq_id, "Сцена не найдена")
                body, markup = self._render_scenes_screen(page)
                self._edit_or_send_panel(token, chat_id, effective_msg_id, body, markup)
                return

            if action in ("all", "none"):
                page = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
                flag = action == "all"
                for sc in scenes:
                    sc["enabled"] = flag
                self._api.save_project_scenes(proj["path"], scenes, notify_ui=True)
                answer_callback_query(
                    token, cq_id, "Выбраны все сцены" if flag else "Все сцены сняты"
                )
                body, markup = self._render_scenes_screen(page)
                self._edit_or_send_panel(token, chat_id, effective_msg_id, body, markup)
                return

            if action == "fr":
                idx = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else -1
                page = int(parts[3]) if len(parts) > 3 and parts[3].isdigit() else 0
                if not (0 <= idx < len(scenes)):
                    answer_callback_query(token, cq_id, "Сцена не найдена")
                    return
                sc = scenes[idx]
                self._pending_input = {
                    "type": "frames",
                    "scene_index": idx,
                    "blend_path": proj["path"],
                    "page": page,
                    "ts": time.monotonic(),
                }
                answer_callback_query(token, cq_id)
                body = (
                    f"🎞 <b>Диапазон кадров для сцены «{escape_html(sc.get('name', ''))}»</b>\n\n"
                    f"Сейчас: <code>{sc.get('frame_start', 1)}..{sc.get('frame_end', 1)}</code> (шаг {sc.get('frame_step', 1)})\n\n"
                    "Отправь новым сообщением:\n"
                    "- <code>1-120</code> (от 1 до 120)\n"
                    "- <code>10-250:2</code> (с шагом 2)\n"
                    "- <code>45</code> (один кадр)"
                )
                markup = {"inline_keyboard": [[{"text": "Отмена", "callback_data": "sc:fr_cancel"}]]}
                self._edit_or_send_panel(token, chat_id, effective_msg_id, body, markup)
                return

        # Render settings controls
        if group == "cfg":
            settings = self._api.get_settings_snapshot()
            if action == "ov":
                nxt = not bool(settings.get("override_render_settings", True))
                self._api.update_settings({"override_render_settings": nxt})
                answer_callback_query(
                    token, cq_id, "Переопределение вкл" if nxt else "Будут настройки .blend"
                )
                body, markup = self._render_settings_screen()
                self._edit_or_send_panel(token, chat_id, effective_msg_id, body, markup)
                return

            if action == "eng":
                cur = str(settings.get("render_engine") or "keep")
                nxt = (
                    ENGINE_CYCLE[(ENGINE_CYCLE.index(cur) + 1) % len(ENGINE_CYCLE)]
                    if cur in ENGINE_CYCLE
                    else "CYCLES"
                )
                self._api.update_settings({"render_engine": nxt, "override_render_settings": True})
                answer_callback_query(token, cq_id, f"Движок: {ENGINE_LABELS.get(nxt, nxt)}")
                body, markup = self._render_settings_screen()
                self._edit_or_send_panel(token, chat_id, effective_msg_id, body, markup)
                return

            if action == "dev":
                cur = str(settings.get("cycles_device") or "keep")
                nxt = (
                    DEVICE_CYCLE[(DEVICE_CYCLE.index(cur) + 1) % len(DEVICE_CYCLE)]
                    if cur in DEVICE_CYCLE
                    else "GPU"
                )
                self._api.update_settings({"cycles_device": nxt, "override_render_settings": True})
                answer_callback_query(token, cq_id, f"Устройство: {DEVICE_LABELS.get(nxt, nxt)}")
                body, markup = self._render_settings_screen()
                self._edit_or_send_panel(token, chat_id, effective_msg_id, body, markup)
                return

            if action == "den":
                nxt = not bool(settings.get("use_denoising", True))
                self._api.update_settings({"use_denoising": nxt, "override_render_settings": True})
                answer_callback_query(token, cq_id, "Денойз вкл" if nxt else "Денойз выкл")
                body, markup = self._render_settings_screen()
                self._edit_or_send_panel(token, chat_id, effective_msg_id, body, markup)
                return

            if action == "deng":
                cur = str(settings.get("denoiser") or "AUTO")
                nxt = (
                    DENOISER_CYCLE[(DENOISER_CYCLE.index(cur) + 1) % len(DENOISER_CYCLE)]
                    if cur in DENOISER_CYCLE
                    else "AUTO"
                )
                self._api.update_settings({"denoiser": nxt, "override_render_settings": True})
                answer_callback_query(token, cq_id, f"Денойзер: {DENOISER_LABELS.get(nxt, nxt)}")
                body, markup = self._render_settings_screen()
                self._edit_or_send_panel(token, chat_id, effective_msg_id, body, markup)
                return

            if action == "fmt":
                cur = str(settings.get("output_format") or "keep")
                nxt = (
                    FORMAT_CYCLE[(FORMAT_CYCLE.index(cur) + 1) % len(FORMAT_CYCLE)]
                    if cur in FORMAT_CYCLE
                    else "PNG"
                )
                self._api.update_settings({"output_format": nxt, "override_render_settings": True})
                answer_callback_query(token, cq_id, f"Формат: {FORMAT_LABELS.get(nxt, nxt)}")
                body, markup = self._render_settings_screen()
                self._edit_or_send_panel(token, chat_id, effective_msg_id, body, markup)
                return

            if action == "smp":
                val = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 128
                self._api.update_settings({"samples": val, "override_render_settings": True})
                answer_callback_query(token, cq_id, f"Сэмплы: {val}")
                body, markup = self._render_settings_screen()
                self._edit_or_send_panel(token, chat_id, effective_msg_id, body, markup)
                return

            if action == "smp_custom":
                self._pending_input = {"type": "samples", "ts": time.monotonic()}
                answer_callback_query(token, cq_id)
                body = (
                    "🔢 <b>Свои сэмплы</b>\n\n"
                    "Отправь число сэмплов в чат (от 1 до 16384, например: <code>96</code> или <code>384</code>)."
                )
                markup = {"inline_keyboard": [[{"text": "Отмена", "callback_data": "m:cfg"}]]}
                self._edit_or_send_panel(token, chat_id, effective_msg_id, body, markup)
                return

            if action == "res":
                val = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 100
                self._api.update_settings(
                    {"resolution_percentage": val, "override_render_settings": True}
                )
                answer_callback_query(token, cq_id, f"Масштаб: {val}%")
                body, markup = self._render_settings_screen()
                self._edit_or_send_panel(token, chat_id, effective_msg_id, body, markup)
                return

            if action == "after":
                val = parts[2] if len(parts) > 2 else "sound"
                if val in AFTER_FINISH_LABELS:
                    self._api.update_settings({"after_finish": val})
                    answer_callback_query(
                        token, cq_id, f"После рендера: {AFTER_FINISH_LABELS[val]}"
                    )
                else:
                    answer_callback_query(token, cq_id, "Неизвестное действие")
                body, markup = self._render_power_screen()
                self._edit_or_send_panel(token, chat_id, effective_msg_id, body, markup)
                return

        # PC Power actions (always 2-step confirmation)
        if group == "pow":
            if action == "show_win":
                res = self._api.show_main_window() if hasattr(self._api, "show_main_window") else {"ok": False}
                if res.get("ok"):
                    answer_callback_query(token, cq_id, "Окно MultiTool показано на экране ПК")
                else:
                    answer_callback_query(
                        token,
                        cq_id,
                        str(res.get("error") or "Не удалось открыть окно"),
                        show_alert=True,
                    )
                return

            if action == "sleep_ask":
                answer_callback_query(token, cq_id)
                running = bool(self._api.get_render_status().get("running"))
                warn = "\n⚠️ <b>Сейчас идёт рендер!</b> Сон приостановит его." if running else ""
                body = f"😴 <b>Отправить ПК в сон прямо сейчас?</b>{warn}"
                markup = {
                    "inline_keyboard": [
                        [
                            {"text": "Да, в сон", "callback_data": "pow:sleep_ok"},
                            {"text": "Отмена", "callback_data": "m:pow"},
                        ]
                    ]
                }
                self._edit_or_send_panel(token, chat_id, effective_msg_id, body, markup)
                return

            if action == "sleep_ok":
                answer_callback_query(token, cq_id, "Отправляю ПК в сон...")
                self._edit_or_send_panel(
                    token,
                    chat_id,
                    effective_msg_id,
                    "😴 <b>ПК переходит в режим сна...</b>",
                    {"inline_keyboard": [[{"text": "🏠 Пульт", "callback_data": "m:main"}]]},
                )
                self._api.put_pc_to_sleep_action(delay_sec=1.5)
                return

            if action == "shut_ask":
                answer_callback_query(token, cq_id)
                running = bool(self._api.get_render_status().get("running"))
                warn = "\n⚠️ <b>Сейчас идёт рендер!</b> Он будет прерван." if running else ""
                body = (
                    f"⏻ <b>Выключить ПК через 30 секунд?</b>{warn}\n"
                    "У тебя будет 30 секунд, чтобы отменить выключение."
                )
                markup = {
                    "inline_keyboard": [
                        [
                            {"text": "Да, выключить", "callback_data": "pow:shut_ok"},
                            {"text": "Отмена", "callback_data": "m:pow"},
                        ]
                    ]
                }
                self._edit_or_send_panel(token, chat_id, effective_msg_id, body, markup)
                return

            if action == "shut_ok":
                res = self._api.schedule_pc_shutdown_action(30)
                if res.get("ok"):
                    answer_callback_query(token, cq_id, "Выключение через 30 сек")
                    body = (
                        "⏻ <b>ПК выключится через 30 секунд.</b>\n"
                        "Если передумал, жми кнопку ниже:"
                    )
                    markup = {
                        "inline_keyboard": [
                            [{"text": "🛑 Отменить выключение", "callback_data": "pow:shut_cancel"}],
                            [{"text": "🏠 Пульт", "callback_data": "m:main"}],
                        ]
                    }
                    self._edit_or_send_panel(token, chat_id, effective_msg_id, body, markup)
                else:
                    answer_callback_query(
                        token, cq_id, str(res.get("error") or "Ошибка"), show_alert=True
                    )
                return

            if action == "shut_cancel":
                res = self._api.cancel_pc_shutdown_action()
                if res.get("ok"):
                    answer_callback_query(token, cq_id, "Выключение/сон отменены")
                    body, markup = self._render_power_screen(banner="✅ Автодействие питания ПК отменено.\n\n")
                else:
                    answer_callback_query(
                        token, cq_id, str(res.get("error") or "Не было запланировано")
                    )
                    body, markup = self._render_power_screen()
                with self._lock:
                    is_active_panel = effective_msg_id is not None and effective_msg_id == self._panel_message_id
                if is_active_panel:
                    self._edit_or_send_panel(token, chat_id, effective_msg_id, body, markup)
                else:
                    # Clicked from a render report: send a new panel without overwriting the report
                    self._send_new_panel(token, chat_id, body, markup)
                return

        answer_callback_query(token, cq_id)

    # ------------------------------------------------------------------
    # Preview Frame Finder & Sender
    # ------------------------------------------------------------------
    def _find_latest_render_file(self, preferred_dir: str = "") -> Path | None:
        settings = self._api.get_settings_snapshot()
        return find_latest_render_file(
            self._api.get_render_status(),
            self._get_active_project(),
            output_base_dir=str(settings.get("output_base_dir") or ""),
            preferred_dir=preferred_dir,
            use_cache=False,
        )

    def send_latest_preview(
        self,
        token: str | None = None,
        chat_id: str | None = None,
        *,
        preferred_dir: str = "",
        extra_caption: str = "",
        notify_chat_on_error: bool = True,
    ) -> dict[str, Any]:
        settings = self._api.get_settings_snapshot()
        tok = str(token or settings.get("telegram_bot_token") or "").strip()
        cid = str(chat_id or settings.get("telegram_chat_id") or "").strip()
        if not tok or not cid:
            return {"ok": False, "error": "Telegram не настроен"}

        latest = self._find_latest_render_file(preferred_dir=preferred_dir)
        if latest is None:
            if notify_chat_on_error:
                send_telegram_message(
                    tok,
                    cid,
                    "🖼 Пока нет ни одного отрендеренного кадра в папках текущего проекта.",
                    reply_markup={
                        "inline_keyboard": [[{"text": "🏠 Пульт", "callback_data": "m:open_main"}]]
                    },
                )
            return {"ok": False, "error": "Файлы не найдены"}

        try:
            st_info = latest.stat()
        except OSError as exc:
            return {"ok": False, "error": f"Не удалось прочитать файл: {exc}"}

        size_bytes = st_info.st_size
        size_mb = size_bytes / (1024 * 1024)
        mod_str = datetime.fromtimestamp(st_info.st_mtime).strftime("%d.%m %H:%M:%S")
        caption = f"🖼 <code>{escape_html(latest.name)}</code> ({size_mb:.2f} МБ · {mod_str})"
        if extra_caption:
            caption = f"{escape_html(extra_caption)}\n{caption}"

        if size_bytes > MAX_DOC_BYTES:
            if notify_chat_on_error:
                send_telegram_message(
                    tok,
                    cid,
                    f"Файл <code>{escape_html(latest.name)}</code> слишком большой для Telegram ({size_mb:.1f} МБ, лимит 50 МБ).",
                    parse_mode="HTML",
                )
            return {"ok": False, "error": "Файл превышает лимит 50 МБ"}

        ext = latest.suffix.lower()
        # Use m:open_main so tapping "Пульт" under a photo never deletes the photo!
        kb = {
            "inline_keyboard": [
                [
                    {"text": "🔄 Ещё раз превью", "callback_data": "r:preview"},
                    {"text": "🏠 Пульт", "callback_data": "m:open_main"},
                ]
            ]
        }
        if ext in _TG_NATIVE_PHOTO_EXTS and size_bytes <= MAX_PHOTO_BYTES:
            res = send_telegram_photo(
                tok, cid, latest, caption=caption, reply_markup=kb, parse_mode="HTML"
            )
            if res.get("ok"):
                return res
            # Fallback to document if Telegram rejects photo dimensions/ratio
        return send_telegram_document(
            tok, cid, latest, caption=caption, reply_markup=kb, parse_mode="HTML"
        )

    # ------------------------------------------------------------------
    # Screen Renderers
    # ------------------------------------------------------------------
    def _get_active_project(self) -> dict[str, Any] | None:
        return self._api.get_active_project()

    def _render_main_screen(self, prefix: str = "") -> tuple[str, dict[str, Any]]:
        st = self._api.get_render_status()
        settings = self._api.get_settings_snapshot()
        proj = self._get_active_project()

        running = bool(st.get("running"))
        paused = bool(st.get("paused"))
        pause_req = bool(st.get("pause_requested"))
        inspecting = bool(self._api.is_inspecting())

        if running and paused:
            state_line = "🟡 <b>На паузе</b>"
        elif running and pause_req:
            state_line = "🟡 <b>Пауза после кадра...</b>"
        elif running:
            state_line = "🔵 <b>Идёт рендер</b>"
        elif inspecting:
            state_line = "⏳ <b>Читаю .blend проект...</b>"
        else:
            state_line = "🟢 <b>Готов к работе</b>"

        lines = [f"{prefix}🎛 <b>MultiTool · Blender Render</b>", f"Статус: {state_line}"]

        if proj:
            scenes = proj.get("scenes") or []
            sel_count = sum(1 for s in scenes if s.get("enabled"))
            lines.append(
                f"Проект: <code>{escape_html(proj.get('name', ''))}</code> (сцен: {sel_count}/{len(scenes)})"
            )
        else:
            lines.append("Проект: <i>не выбран</i>")

        if running:
            sc_name = st.get("current_scene") or "-"
            sc_idx = int(st.get("scene_index") or 1)
            tot_sc = int(st.get("total_scenes") or 1)
            cur_f = int(st.get("current_frame") or 0)
            done_f = int(st.get("done_frames") or 0)
            tot_f = max(1, int(st.get("total_frames") or 1))
            pct = min(100, int(round((done_f / tot_f) * 100)))
            bar = _progress_bar(done_f, tot_f)
            lines.append("")
            lines.append(f"Сцена {sc_idx}/{tot_sc}: <b>{escape_html(sc_name)}</b>")
            lines.append(f"Кадр: <code>{cur_f}</code> ({done_f}/{tot_f}) · {pct}%")
            lines.append(f"<code>[{bar}]</code>")

            detail_parts: list[str] = []
            if st.get("sample_progress"):
                detail_parts.append(f"Сэмплы: {st['sample_progress']}")
            if st.get("remaining"):
                detail_parts.append(f"Кадр ост.: {st['remaining']}")
            if detail_parts:
                lines.append(" · ".join(detail_parts))

            elapsed_str = format_duration_ru(float(st.get("elapsed") or 0))
            time_parts = [f"Прошло: {elapsed_str}"]
            last_ft = st.get("last_frame_time")
            if last_ft is not None:
                time_parts.append(f"Кадр: {float(last_ft):.1f}с")
                eta = compute_render_eta(st)
                if eta is not None:
                    time_parts.append(f"Сцена ~{format_duration_ru(eta)}")
            lines.append(" | ".join(time_parts))

        lines.append("")
        if settings.get("override_render_settings", True):
            eng = ENGINE_LABELS.get(str(settings.get("render_engine") or "keep"), "Из проекта")
            dev = DEVICE_LABELS.get(str(settings.get("cycles_device") or "keep"), "Из проекта")
            smp = int(settings.get("samples") or 128)
            res_pct = int(settings.get("resolution_percentage") or 100)
            fmt = FORMAT_LABELS.get(str(settings.get("output_format") or "keep"), "Из проекта")
            lines.append(f"Настройки: {eng} · {dev} · {smp} сэмплов · {res_pct}% · {fmt}")
        else:
            lines.append("Настройки: из самого .blend файла")

        after = AFTER_FINISH_LABELS.get(str(settings.get("after_finish") or "sound"), "Звук")
        lines.append(f"После рендера: {after}")

        rows: list[list[dict[str, Any]]] = []
        if running:
            pause_btn = (
                {"text": "▶ Продолжить", "callback_data": "r:pause"}
                if paused
                else {"text": "⏸ Пауза", "callback_data": "r:pause"}
            )
            rows.append([pause_btn, {"text": "⏹ Стоп", "callback_data": "r:stop_ask"}])
            rows.append(
                [
                    {"text": "🖼 Последний кадр", "callback_data": "r:preview"},
                    {"text": "🔄 Обновить", "callback_data": "m:main"},
                ]
            )
        else:
            rows.append(
                [
                    {"text": "▶ Запустить рендер", "callback_data": "r:start"},
                    {"text": "🔄 Обновить", "callback_data": "m:main"},
                ]
            )
            if proj:
                rows.append(
                    [
                        {"text": "🖼 Последний кадр", "callback_data": "r:preview"},
                        {"text": "🔁 Перечитать .blend", "callback_data": "r:reload"},
                    ]
                )

        rows.append(
            [
                {"text": "📁 Проект / Файл", "callback_data": "m:proj:0"},
                {"text": "🎬 Сцены", "callback_data": "m:scenes:0"},
            ]
        )
        rows.append(
            [
                {"text": "⚙ Настройки", "callback_data": "m:cfg"},
                {"text": "🎙 Whisper", "callback_data": "m:whisp"},
                {"text": "✨ Апскейл", "callback_data": "m:upscale"},
            ]
        )
        rows.append(
            [
                {"text": "⚡ Питание ПК", "callback_data": "m:pow"},
                {"text": "🖥 Показать окно", "callback_data": "pow:show_win"},
            ]
        )
        if self._api.is_shutdown_scheduled():
            rows.append([{"text": "🛑 Отменить выключение ПК", "callback_data": "pow:shut_cancel"}])

        return "\n".join(lines), {"inline_keyboard": rows}

    def _render_projects_screen(self, page: int = 0, banner: str = "") -> tuple[str, dict[str, Any]]:
        projects = self._api.get_projects_snapshot()
        active = self._get_active_project()
        active_path = (active.get("path") or "").lower() if active else ""

        per_page = 6
        total_pages = max(1, (len(projects) + per_page - 1) // per_page)
        page = max(0, min(page, total_pages - 1))
        chunk = projects[page * per_page : (page + 1) * per_page]

        lines = [f"{banner}📁 <b>Выбор .blend проекта</b>"]
        if not projects:
            lines.append(
                "Недавних проектов пока нет. Открой файл с диска через кнопку ниже или пришли путь в чат."
            )
        else:
            lines.append(f"Недавние проекты ({len(projects)}):")

        rows: list[list[dict[str, str]]] = []
        for p in chunk:
            p_path = str(p.get("path") or "")
            tok = self._register_path(p_path)
            is_cur = p_path.lower() == active_path
            prefix = "✅ " if is_cur else "📄 "
            sc_cnt = p.get("scene_count") or len(p.get("scenes") or [])
            label = f"{prefix}{_short_label(p.get('name', 'project.blend'), 28)} ({sc_cnt})"
            rows.append([{"text": label, "callback_data": f"p:load:{tok}"}])

        if total_pages > 1:
            nav: list[dict[str, str]] = []
            if page > 0:
                nav.append({"text": "⬅ Назад", "callback_data": f"m:proj:{page - 1}"})
            nav.append({"text": f"{page + 1}/{total_pages}", "callback_data": f"m:proj:{page}"})
            if page + 1 < total_pages:
                nav.append({"text": "Далее ➡", "callback_data": f"m:proj:{page + 1}"})
            rows.append(nav)

        allowed_root = str(
            self._api.get_settings_snapshot().get("telegram_projects_dir") or ""
        ).strip()
        if allowed_root:
            rows.append([{"text": "📂 Обзор папки проектов", "callback_data": "b:root"}])
        else:
            rows.append(
                [
                    {"text": "📂 Обзор папок на диске", "callback_data": "b:root"},
                    {"text": "💾 Диски", "callback_data": "b:drives"},
                ]
            )
        rows.append([{"text": "🏠 Пульт", "callback_data": "m:main"}])
        return "\n".join(lines), {"inline_keyboard": rows}

    def _render_drives_screen(self) -> tuple[str, dict[str, Any]]:
        drives = list_windows_drives()
        lines = ["💾 <b>Выбор диска</b>", "Выбери диск, чтобы найти <code>.blend</code> файл:"]
        rows: list[list[dict[str, str]]] = []
        row: list[dict[str, str]] = []
        for d in drives:
            tok = self._register_path(d["path"], pin=True)
            row.append({"text": f"💾 {d['name']}", "callback_data": f"b:dir:{tok}:0"})
            if len(row) == 3:
                rows.append(row)
                row = []
        if row:
            rows.append(row)
        rows.append(
            [
                {"text": "📁 Недавние", "callback_data": "m:proj:0"},
                {"text": "🏠 Пульт", "callback_data": "m:main"},
            ]
        )
        return "\n".join(lines), {"inline_keyboard": rows}

    def _render_browse_dir(self, directory: str, page: int = 0) -> tuple[str, dict[str, Any]]:
        allowed_root = str(
            self._api.get_settings_snapshot().get("telegram_projects_dir") or ""
        ).strip()
        listing = list_directory_blend_entries(directory, allowed_root=allowed_root)
        if not listing.get("ok"):
            lines = [
                f"📂 <code>{escape_html(directory)}</code>",
                f"❌ {escape_html(listing.get('error', 'Ошибка чтения папки'))}",
            ]
            if allowed_root:
                rows = [
                    [
                        {"text": "📁 Недавние", "callback_data": "m:proj:0"},
                        {"text": "🏠 Пульт", "callback_data": "m:main"},
                    ]
                ]
            else:
                rows = [
                    [
                        {"text": "💾 Диски", "callback_data": "b:drives"},
                        {"text": "🏠 Пульт", "callback_data": "m:main"},
                    ]
                ]
            return "\n".join(lines), {"inline_keyboard": rows}

        entries = listing.get("entries") or []
        per_page = 8
        total_pages = max(1, (len(entries) + per_page - 1) // per_page)
        page = max(0, min(page, total_pages - 1))
        chunk = entries[page * per_page : (page + 1) * per_page]

        blend_count = sum(1 for e in entries if e["type"] == "blend")
        dir_count = sum(1 for e in entries if e["type"] == "dir")
        lines = [
            f"📂 <code>{escape_html(listing['path'])}</code>",
            f"Папок: {dir_count} · Файлов .blend: {blend_count}",
        ]
        if not entries:
            lines.append("<i>В этой папке нет подпапок и .blend файлов.</i>")

        rows: list[list[dict[str, str]]] = []
        for e in chunk:
            tok = self._register_path(e["path"])
            if e["type"] == "dir":
                rows.append(
                    [{"text": f"📁 {_short_label(e['name'], 34)}", "callback_data": f"b:dir:{tok}:0"}]
                )
            else:
                sz = e.get("size_mb", 0)
                rows.append(
                    [
                        {
                            "text": f"🟠 {_short_label(e['name'], 28)} ({sz} МБ)",
                            "callback_data": f"b:open:{tok}",
                        }
                    ]
                )

        if total_pages > 1:
            cur_tok = self._register_path(listing["path"])
            nav: list[dict[str, str]] = []
            if page > 0:
                nav.append({"text": "⬅", "callback_data": f"b:dir:{cur_tok}:{page - 1}"})
            nav.append(
                {"text": f"{page + 1}/{total_pages}", "callback_data": f"b:dir:{cur_tok}:{page}"}
            )
            if page + 1 < total_pages:
                nav.append({"text": "➡", "callback_data": f"b:dir:{cur_tok}:{page + 1}"})
            rows.append(nav)

        top_nav: list[dict[str, str]] = []
        parent = listing.get("parent") or ""
        if parent:
            ptok = self._register_path(parent)
            top_nav.append({"text": "⬆ Вверх", "callback_data": f"b:dir:{ptok}:0"})
        if not allowed_root:
            top_nav.append({"text": "💾 Диски", "callback_data": "b:drives"})
        top_nav.append({"text": "🏠 Пульт", "callback_data": "m:main"})
        rows.append(top_nav)
        return "\n".join(lines), {"inline_keyboard": rows}

    def _render_scenes_screen(self, page: int = 0, banner: str = "") -> tuple[str, dict[str, Any]]:
        proj = self._get_active_project()
        if not proj:
            return (
                f"{banner}🎬 <b>Сцены</b>\n\nСначала выбери <code>.blend</code> проект.",
                {
                    "inline_keyboard": [
                        [{"text": "📁 Выбрать проект", "callback_data": "m:proj:0"}],
                        [{"text": "🏠 Пульт", "callback_data": "m:main"}],
                    ]
                },
            )

        scenes = proj.get("scenes") or []
        per_page = 6
        total_pages = max(1, (len(scenes) + per_page - 1) // per_page)
        page = max(0, min(page, total_pages - 1))
        chunk = scenes[page * per_page : (page + 1) * per_page]
        sel_cnt = sum(1 for s in scenes if s.get("enabled"))

        lines = [
            f"{banner}🎬 <b>Сцены: {escape_html(proj.get('name', ''))}</b>",
            f"Выбрано: <b>{sel_cnt} из {len(scenes)}</b>",
            "",
        ]
        rows: list[list[dict[str, str]]] = []
        for offset_i, sc in enumerate(chunk):
            real_idx = page * per_page + offset_i
            on = bool(sc.get("enabled"))
            mark = "✅" if on else "⬜"
            f_start = sc.get("frame_start", 1)
            f_end = sc.get("frame_end", f_start)
            f_step = sc.get("frame_step", 1)
            cam = sc.get("camera") or "нет камеры"
            lines.append(
                f"{mark} <b>{escape_html(sc.get('name', ''))}</b> · <code>{f_start}..{f_end}</code>"
                + (f" (шаг {f_step})" if int(f_step or 1) > 1 else "")
                + f" · {escape_html(cam)}"
            )
            rows.append(
                [
                    {
                        "text": f"{mark} {_short_label(sc.get('name', ''), 22)}",
                        "callback_data": f"sc:tog:{real_idx}:{page}",
                    },
                    {
                        "text": f"🎞 {f_start}..{f_end}",
                        "callback_data": f"sc:fr:{real_idx}:{page}",
                    },
                ]
            )

        if total_pages > 1:
            nav: list[dict[str, str]] = []
            if page > 0:
                nav.append({"text": "⬅", "callback_data": f"m:scenes:{page - 1}"})
            nav.append({"text": f"{page + 1}/{total_pages}", "callback_data": f"m:scenes:{page}"})
            if page + 1 < total_pages:
                nav.append({"text": "➡", "callback_data": f"m:scenes:{page + 1}"})
            rows.append(nav)

        rows.append(
            [
                {"text": "✅ Выбрать все", "callback_data": f"sc:all:{page}"},
                {"text": "⬜ Снять все", "callback_data": f"sc:none:{page}"},
            ]
        )
        rows.append(
            [
                {"text": "▶ Запустить рендер", "callback_data": "r:start"},
                {"text": "🏠 Пульт", "callback_data": "m:main"},
            ]
        )
        return "\n".join(lines), {"inline_keyboard": rows}

    def _render_settings_screen(self, banner: str = "") -> tuple[str, dict[str, Any]]:
        s = self._api.get_settings_snapshot()
        ov = bool(s.get("override_render_settings", True))
        eng = ENGINE_LABELS.get(str(s.get("render_engine") or "keep"), "Из проекта")
        dev = DEVICE_LABELS.get(str(s.get("cycles_device") or "keep"), "Из проекта")
        smp = int(s.get("samples") or 128)
        res_pct = int(s.get("resolution_percentage") or 100)
        den = "Вкл" if s.get("use_denoising", True) else "Выкл"
        deng = DENOISER_LABELS.get(str(s.get("denoiser") or "AUTO"), "Авто")
        fmt = FORMAT_LABELS.get(str(s.get("output_format") or "keep"), "Из проекта")

        lines = [
            f"{banner}⚙ <b>Настройки рендера</b>",
            f"Переопределение: <b>{'Вкл' if ov else 'Выкл (из .blend)'}</b>",
            f"Движок: <b>{eng}</b> · Устройство: <b>{dev}</b>",
            f"Сэмплы: <b>{smp}</b> · Масштаб: <b>{res_pct}%</b>",
            f"Денойз: <b>{den}</b> ({deng}) · Формат: <b>{fmt}</b>",
        ]
        rows = [
            [
                {
                    "text": f"Переопределять настройки: {'✅ Вкл' if ov else '⬜ Выкл'}",
                    "callback_data": "cfg:ov",
                }
            ],
            [
                {"text": f"Движок: {eng}", "callback_data": "cfg:eng"},
                {"text": f"Устройство: {dev}", "callback_data": "cfg:dev"},
            ],
            [
                {"text": f"Сэмплы: {smp}", "callback_data": "m:smp"},
                {"text": f"Масштаб: {res_pct}%", "callback_data": "m:res"},
            ],
            [
                {"text": f"Денойз: {den}", "callback_data": "cfg:den"},
                {"text": f"Денойзер: {deng}", "callback_data": "cfg:deng"},
            ],
            [{"text": f"Формат вывода: {fmt}", "callback_data": "cfg:fmt"}],
            [{"text": "🏠 Пульт", "callback_data": "m:main"}],
        ]
        return "\n".join(lines), {"inline_keyboard": rows}

    def _render_samples_screen(self) -> tuple[str, dict[str, Any]]:
        cur = int(self._api.get_settings_snapshot().get("samples") or 128)
        presets = [32, 64, 128, 256, 512, 1024]
        row1 = [
            {"text": f"{'✅ ' if v == cur else ''}{v}", "callback_data": f"cfg:smp:{v}"}
            for v in presets[:3]
        ]
        row2 = [
            {"text": f"{'✅ ' if v == cur else ''}{v}", "callback_data": f"cfg:smp:{v}"}
            for v in presets[3:]
        ]
        return (
            f"🔢 <b>Выбор сэмплов</b>\nТекущее значение: <b>{cur}</b>",
            {
                "inline_keyboard": [
                    row1,
                    row2,
                    [{"text": "✏ Ввести своё число", "callback_data": "cfg:smp_custom"}],
                    [{"text": "⬅ Назад к настройкам", "callback_data": "m:cfg"}],
                ]
            },
        )

    def _render_resolution_screen(self) -> tuple[str, dict[str, Any]]:
        cur = int(self._api.get_settings_snapshot().get("resolution_percentage") or 100)
        presets = [25, 50, 75, 100, 150, 200]
        row1 = [
            {"text": f"{'✅ ' if v == cur else ''}{v}%", "callback_data": f"cfg:res:{v}"}
            for v in presets[:3]
        ]
        row2 = [
            {"text": f"{'✅ ' if v == cur else ''}{v}%", "callback_data": f"cfg:res:{v}"}
            for v in presets[3:]
        ]
        return (
            f"📐 <b>Масштаб разрешения</b>\nТекущее значение: <b>{cur}%</b>",
            {
                "inline_keyboard": [
                    row1,
                    row2,
                    [{"text": "⬅ Назад к настройкам", "callback_data": "m:cfg"}],
                ]
            },
        )

    def _render_power_screen(self, banner: str = "") -> tuple[str, dict[str, Any]]:
        after = str(self._api.get_settings_snapshot().get("after_finish") or "sound")
        after_lbl = AFTER_FINISH_LABELS.get(after, after)
        lines = [
            f"{banner}⚡ <b>Питание ПК</b>",
            f"Действие после завершения рендера: <b>{after_lbl}</b>",
            "",
            "Выбери, что сделать после рендера, или выполни действие вручную:",
        ]
        rows = [
            [
                {"text": f"{'✅ ' if after == 'none' else ''}Ничего", "callback_data": "cfg:after:none"},
                {"text": f"{'✅ ' if after == 'sound' else ''}Звук", "callback_data": "cfg:after:sound"},
                {"text": f"{'✅ ' if after == 'open_folder' else ''}Папка", "callback_data": "cfg:after:open_folder"},
            ],
            [
                {"text": f"{'✅ ' if after == 'sleep' else ''}Сон после рендера", "callback_data": "cfg:after:sleep"},
                {"text": f"{'✅ ' if after == 'shutdown' else ''}Выкл после рендера", "callback_data": "cfg:after:shutdown"},
            ],
            [
                {"text": "😴 Сон сейчас", "callback_data": "pow:sleep_ask"},
                {"text": "⏻ Выключить сейчас", "callback_data": "pow:shut_ask"},
            ],
            [
                {"text": "🖥 Показать окно ПК", "callback_data": "pow:show_win"},
                {"text": "🛑 Отменить выключение", "callback_data": "pow:shut_cancel"},
            ],
            [{"text": "🏠 Пульт", "callback_data": "m:main"}],
        ]
        return "\n".join(lines), {"inline_keyboard": rows}

    # ------------------------------------------------------------------
    # Pocket Whisper (F-02): Media Reception, Queue & Inline Export
    # ------------------------------------------------------------------
    @staticmethod
    def _extract_media_info(msg: dict[str, Any]) -> dict[str, Any] | None:
        if not isinstance(msg, dict):
            return None
        if isinstance(msg.get("voice"), dict):
            v = msg["voice"]
            return {
                "kind": "voice",
                "file_id": str(v.get("file_id") or ""),
                "file_size": int(v.get("file_size") or 0),
                "duration": float(v.get("duration") or 0),
                "ext": ".ogg",
                "title": f"Telegram голосовое {datetime.now().strftime('%d.%m %H:%M')}",
            }
        if isinstance(msg.get("video_note"), dict):
            vn = msg["video_note"]
            return {
                "kind": "video_note",
                "file_id": str(vn.get("file_id") or ""),
                "file_size": int(vn.get("file_size") or 0),
                "duration": float(vn.get("duration") or 0),
                "ext": ".mp4",
                "title": f"Telegram кружок {datetime.now().strftime('%d.%m %H:%M')}",
            }
        if isinstance(msg.get("audio"), dict):
            a = msg["audio"]
            fname = str(a.get("file_name") or a.get("title") or "").strip()
            ext = Path(fname).suffix.lower() if fname else ".mp3"
            if ext not in MEDIA_EXTENSIONS:
                ext = ".mp3"
            stem = Path(fname).stem if fname else f"Telegram аудио {datetime.now().strftime('%d.%m %H:%M')}"
            return {
                "kind": "audio",
                "file_id": str(a.get("file_id") or ""),
                "file_size": int(a.get("file_size") or 0),
                "duration": float(a.get("duration") or 0),
                "ext": ext,
                "title": stem,
            }
        if isinstance(msg.get("video"), dict):
            vid = msg["video"]
            fname = str(vid.get("file_name") or "").strip()
            ext = Path(fname).suffix.lower() if fname else ".mp4"
            if ext not in MEDIA_EXTENSIONS:
                ext = ".mp4"
            stem = Path(fname).stem if fname else f"Telegram видео {datetime.now().strftime('%d.%m %H:%M')}"
            return {
                "kind": "video",
                "file_id": str(vid.get("file_id") or ""),
                "file_size": int(vid.get("file_size") or 0),
                "duration": float(vid.get("duration") or 0),
                "ext": ext,
                "title": stem,
            }
        if isinstance(msg.get("document"), dict):
            doc = msg["document"]
            fname = str(doc.get("file_name") or "").strip()
            ext = Path(fname).suffix.lower() if fname else ""
            if ext in MEDIA_EXTENSIONS:
                return {
                    "kind": "document",
                    "file_id": str(doc.get("file_id") or ""),
                    "file_size": int(doc.get("file_size") or 0),
                    "duration": 0.0,
                    "ext": ext,
                    "title": Path(fname).stem or f"Telegram файл {datetime.now().strftime('%d.%m %H:%M')}",
                }
        return None

    def _render_whisper_screen(self, banner: str = "") -> tuple[str, dict[str, Any]]:
        s = self._api.get_settings_snapshot()
        en = s.get("tg_whisper_enabled", True)
        diar = bool(s.get("tg_whisper_diarize", False))
        hist = s.get("tg_whisper_save_history", True)
        model = str(s.get("model") or "large-v3-turbo")
        during_lbl = {
            "cpu": "На CPU",
            "ask": "Спрашивать в чате",
            "defer": "После рендера",
        }.get(str(s.get("tg_whisper_during_render") or "cpu"), "На CPU")
        with self._lock:
            q_len = self._whisper_queue.qsize() + self._whisper_active_count
            def_len = len(self._whisper_deferred)

        lines = [
            f"{banner}🎙 <b>Карманный Whisper (Telegram)</b>",
            f"Модель: <code>{escape_html(model)}</code>",
            f"В очереди: <b>{q_len}</b>" + (f" · Отложено: <b>{def_len}</b>" if def_len else ""),
            f"При рендере Blender: <b>{during_lbl}</b>",
            "",
            "Перешли сюда голосовое, кружок, аудио или видео (до 20 МБ).",
            "Подписи-модификаторы: <code>ru</code>, <code>en</code>, <code>srt</code>, <code>speakers</code>.",
        ]
        rows = [
            [
                {
                    "text": f"Приём голосовых: {'✅ Вкл' if en else '⬜ Выкл'}",
                    "callback_data": "tw:tog_en",
                }
            ],
            [
                {
                    "text": f"Диаризация в TG: {'✅ Вкл' if diar else '⬜ Выкл'}",
                    "callback_data": "tw:tog_diar",
                }
            ],
            [
                {
                    "text": f"Сохранять в историю ПК: {'✅ Вкл' if hist else '⬜ Выкл'}",
                    "callback_data": "tw:tog_hist",
                }
            ],
            [{"text": "🏠 Пульт", "callback_data": "m:main"}],
        ]
        return "\n".join(lines), {"inline_keyboard": rows}

    def _handle_media_message(self, token: str, chat_id: str, msg: dict[str, Any]) -> None:
        info = self._extract_media_info(msg)
        if not info or not info.get("file_id"):
            return
        reply_to = msg.get("message_id")
        s = self._api.get_settings_snapshot()
        if not s.get("tg_whisper_enabled", True):
            send_telegram_message(
                token,
                chat_id,
                "Приём голосовых выключен в настройках. Включить можно через /whisper.",
                reply_to_message_id=reply_to,
            )
            return

        fsize = int(info.get("file_size") or 0)
        if fsize > MAX_TG_DOWNLOAD_BYTES:
            mb = round(fsize / (1024 * 1024), 1)
            send_telegram_message(
                token,
                chat_id,
                f"❌ Файл слишком большой ({mb} МБ). Telegram Bot API позволяет скачивать файлы до 20 МБ.",
                reply_to_message_id=reply_to,
            )
            return

        mods = parse_whisper_caption_modifiers(str(msg.get("caption") or ""))
        job: dict[str, Any] = {
            "token": token,
            "chat_id": chat_id,
            "reply_to": reply_to,
            "file_id": info["file_id"],
            "ext": info["ext"],
            "duration": float(info.get("duration") or 0.0),
            "title": info["title"],
            "language": mods["language"],
            "diarize": mods["diarize"] if mods["diarize"] is not None else bool(s.get("tg_whisper_diarize", False)),
            "reply_mode": mods["reply_mode"] or str(s.get("tg_whisper_reply_mode") or "text"),
            "save_history": bool(s.get("tg_whisper_save_history", True)),
            "force_device": None,
            "replace_item_id": None,
            "status_msg_id": None,
        }

        render_running = bool(self._api.get_render_status().get("running"))
        if render_running:
            policy = str(s.get("tg_whisper_during_render") or "cpu")
            if policy == "ask":
                wid = uuid.uuid4().hex[:8]
                with self._lock:
                    if len(self._whisper_pending) >= 20:
                        self._whisper_pending.popitem(last=False)
                    self._whisper_pending[wid] = job
                send_telegram_message(
                    token,
                    chat_id,
                    "🎨 Сейчас идёт рендер Blender. Как расшифровать это аудио?",
                    reply_to_message_id=reply_to,
                    reply_markup={
                        "inline_keyboard": [
                            [
                                {"text": "🖥 На CPU сейчас", "callback_data": f"tw:cpu:{wid}"},
                                {"text": "⏳ После рендера", "callback_data": f"tw:def:{wid}"},
                            ],
                            [{"text": "❌ Отмена", "callback_data": f"tw:drop:{wid}"}],
                        ]
                    },
                )
                return
            if policy == "defer":
                with self._lock:
                    if len(self._whisper_deferred) >= 20:
                        send_telegram_message(
                            token,
                            chat_id,
                            "❌ Очередь отложенных расшифровок переполнена (макс. 20).",
                            reply_to_message_id=reply_to,
                        )
                        return
                    self._whisper_deferred.append(job)
                    pos = len(self._whisper_deferred)
                if not self._api.get_render_status().get("running"):
                    self.on_render_finished()
                    return
                send_telegram_message(
                    token,
                    chat_id,
                    f"⏳ Идёт рендер Blender. Расшифровка отложена (#{pos}) и запустится автоматически после завершения.",
                    reply_to_message_id=reply_to,
                )
                return
            job["force_device"] = "cpu"

        self._enqueue_whisper_job(job)

    def _enqueue_whisper_job(self, job: dict[str, Any]) -> bool:
        token = job["token"]
        chat_id = job["chat_id"]
        dur = float(job.get("duration") or 0.0)
        dur_hint = f" ({_format_mmss(dur)})" if dur > 0 else ""

        with self._lock:
            pending_ahead = self._whisper_queue.qsize() + self._whisper_active_count
        if job.get("status_msg_id") is None:
            status_txt = (
                f"⏳ В очереди (#{pending_ahead + 1}){dur_hint}..."
                if pending_ahead > 0
                else f"⬇️ Скачиваю аудио{dur_hint}..."
            )
            res = send_telegram_message(
                token,
                chat_id,
                status_txt,
                reply_to_message_id=job.get("reply_to"),
            )
            if res.get("ok") and isinstance(res.get("result"), dict):
                job["status_msg_id"] = res["result"].get("message_id")

        try:
            self._whisper_queue.put_nowait(job)
            return True
        except queue.Full:
            if job.get("status_msg_id"):
                edit_telegram_message(
                    token,
                    chat_id,
                    int(job["status_msg_id"]),
                    "❌ Очередь расшифровки переполнена (макс. 20). Попробуй позже.",
                )
            return False

    def on_render_finished(self) -> None:
        """Drain deferred Telegram Whisper and Upscale jobs after Blender render queue finishes."""
        with self._lock:
            if not self._running:
                return
            deferred_w = list(self._whisper_deferred)
            self._whisper_deferred.clear()
            deferred_u = list(self._upscale_deferred)
            self._upscale_deferred.clear()
        for job in deferred_w:
            self._enqueue_whisper_job(job)
        for job in deferred_u:
            self._enqueue_upscale_job(job)

    def _tg_whisper_worker_loop(
        self,
        stop_event: threading.Event,
        wq: queue.Queue[dict[str, Any] | None],
    ) -> None:
        while not stop_event.is_set():
            try:
                job = wq.get(timeout=0.5)
            except queue.Empty:
                continue
            if job is None or stop_event.is_set():
                break
            with self._lock:
                self._whisper_active_count += 1
            try:
                self._process_whisper_job(job, stop_event)
            except Exception as exc:
                if not stop_event.is_set():
                    msg_id = job.get("status_msg_id")
                    if msg_id:
                        edit_telegram_message(
                            job["token"],
                            job["chat_id"],
                            int(msg_id),
                            f"❌ Ошибка расшифровки: {escape_html(str(exc))}",
                            parse_mode="HTML",
                        )
            finally:
                with self._lock:
                    self._whisper_active_count = max(0, self._whisper_active_count - 1)

    def _process_whisper_job(
        self, job: dict[str, Any], stop_event: threading.Event | None = None
    ) -> None:
        if stop_event is not None and stop_event.is_set():
            return
        token = job["token"]
        chat_id = job["chat_id"]
        status_msg_id = job.get("status_msg_id")
        ext = str(job.get("ext") or ".ogg").lower()
        if ext not in MEDIA_EXTENSIONS:
            ext = ".ogg"

        file_info = get_telegram_file(token, job["file_id"])
        if stop_event is not None and stop_event.is_set():
            return
        if not file_info.get("ok"):
            err = str(file_info.get("error") or "Не удалось получить файл от Telegram")
            if status_msg_id:
                edit_telegram_message(token, chat_id, int(status_msg_id), f"❌ {err}")
            return
        if int(file_info.get("file_size") or 0) > MAX_TG_DOWNLOAD_BYTES:
            if status_msg_id:
                edit_telegram_message(
                    token,
                    chat_id,
                    int(status_msg_id),
                    "❌ Файл превышает лимит Telegram Bot API (20 МБ).",
                )
            return

        RECORDINGS_DIR.mkdir(parents=True, exist_ok=True)
        temp_media = RECORDINGS_DIR / f"tg_{uuid.uuid4().hex}{ext}"
        try:
            dl = download_telegram_file(
                token,
                file_info["file_path"],
                temp_media,
                max_bytes=MAX_TG_DOWNLOAD_BYTES,
            )
            if stop_event is not None and stop_event.is_set():
                return
            if not dl.get("ok"):
                err = str(dl.get("error") or "Ошибка загрузки файла")
                if status_msg_id:
                    edit_telegram_message(token, chat_id, int(status_msg_id), f"❌ {err}")
                return

            s = self._api.get_settings_snapshot()
            model_name = str(s.get("model") or "large-v3-turbo")
            dev_hint = (job.get("force_device") or str(s.get("device") or "auto")).upper()
            if status_msg_id:
                edit_telegram_message(
                    token,
                    chat_id,
                    int(status_msg_id),
                    f"🎙 Расшифровываю ({model_name}, {dev_hint})...",
                )

            tr_res = self._api._transcriber.transcribe_external_file(
                temp_media,
                title=str(job.get("title") or "Telegram"),
                source_type="telegram",
                source_name=f"tg{ext}",
                language=job.get("language"),
                diarize=bool(job.get("diarize", False)),
                force_device=job.get("force_device"),
                save_to_history=bool(job.get("save_history", True)),
                replace_item_id=job.get("replace_item_id"),
                stop_event=stop_event,
            )
        finally:
            try:
                if temp_media.exists():
                    temp_media.unlink(missing_ok=True)
            except OSError:
                pass

        if stop_event is not None and stop_event.is_set():
            return

        if not tr_res.get("ok"):
            err = str(tr_res.get("error") or "Не удалось расшифровать аудио")
            if status_msg_id:
                edit_telegram_message(token, chat_id, int(status_msg_id), f"❌ {err}")
            return

        item = tr_res["item"]
        text = str(item.get("text") or "").strip()
        if not text:
            if status_msg_id:
                edit_telegram_message(token, chat_id, int(status_msg_id), "Речь не обнаружена.")
            return

        wid = uuid.uuid4().hex[:8]
        with self._lock:
            if len(self._whisper_cache) >= 30:
                self._whisper_cache.popitem(last=False)
            self._whisper_cache[wid] = {
                "item": item,
                "txt": tr_res.get("txt") or text,
                "srt": tr_res.get("srt") or "",
                "file_id": job["file_id"],
                "ext": ext,
                "title": item.get("title") or "transcript",
                "language": job.get("language"),
                "save_history": bool(job.get("save_history", True)),
                "diarized": bool(job.get("diarize", False)),
            }

        btn_row: list[dict[str, str]] = [
            {"text": "📄 TXT", "callback_data": f"tw:txt:{wid}"},
            {"text": "💬 SRT", "callback_data": f"tw:srt:{wid}"},
        ]
        if not job.get("diarize", False):
            btn_row.append({"text": "👥 Спикеры", "callback_data": f"tw:spk:{wid}"})
        markup = {"inline_keyboard": [btn_row]}

        reply_mode = str(job.get("reply_mode") or "text")
        if reply_mode == "srt":
            header = f"✅ Готово ({_format_mmss(float(item.get('duration') or 0))}, {item.get('model')}). Субтитры во вложении:"
            if status_msg_id:
                edit_telegram_message(token, chat_id, int(status_msg_id), header, reply_markup=markup)
            self._send_whisper_export_doc(token, chat_id, wid, "srt", reply_to=job.get("reply_to"))
            return

        if reply_mode == "text_and_txt" or len(text) > 3500:
            preview = text[:3400].rstrip() + ("\n\n… (полный текст во вложении .txt)" if len(text) > 3400 else "")
            if status_msg_id:
                edit_telegram_message(token, chat_id, int(status_msg_id), preview, reply_markup=markup)
            else:
                send_telegram_message(token, chat_id, preview, reply_markup=markup, reply_to_message_id=job.get("reply_to"))
            self._send_whisper_export_doc(token, chat_id, wid, "txt", reply_to=job.get("reply_to"))
            return

        chunks = split_telegram_chunks(text, limit=3900)
        if not chunks:
            chunks = [text]
        first_markup = markup if len(chunks) == 1 else None
        if status_msg_id:
            edit_telegram_message(token, chat_id, int(status_msg_id), chunks[0], reply_markup=first_markup)
        else:
            send_telegram_message(token, chat_id, chunks[0], reply_markup=first_markup, reply_to_message_id=job.get("reply_to"))
        for idx, chunk in enumerate(chunks[1:], start=1):
            is_last = idx == len(chunks) - 1
            send_telegram_message(
                token,
                chat_id,
                chunk,
                reply_markup=markup if is_last else None,
            )

    def _send_whisper_export_doc(
        self,
        token: str,
        chat_id: str,
        wid: str,
        fmt: str,
        *,
        reply_to: int | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            entry = self._whisper_cache.get(wid)
        if not entry:
            return {"ok": False, "error": "Запись устарела в кэше бота"}
        content = str(entry.get(fmt) or "").strip()
        if not content:
            return {"ok": False, "error": f"Нет данных для формата {fmt.upper()}"}
        RECORDINGS_DIR.mkdir(parents=True, exist_ok=True)
        safe_stem = sanitize_filename(str(entry.get("title") or "transcript"))[:48]
        tmp_dir = RECORDINGS_DIR / f"tg_exp_{uuid.uuid4().hex[:10]}"
        tmp_doc = tmp_dir / f"{safe_stem}.{fmt}"
        try:
            tmp_dir.mkdir(parents=True, exist_ok=True)
            write_text_atomic(tmp_doc, content, do_fsync=False)
            return send_telegram_document(
                token,
                chat_id,
                tmp_doc,
                caption=f"{entry.get('title', 'Расшифровка')} (.{fmt})",
                reply_to_message_id=reply_to,
            )
        finally:
            try:
                if tmp_doc.exists():
                    tmp_doc.unlink(missing_ok=True)
                if tmp_dir.exists():
                    tmp_dir.rmdir()
            except OSError:
                pass

    def _handle_whisper_callback(
        self,
        token: str,
        chat_id: str,
        cq_id: str,
        effective_msg_id: int | None,
        action: str,
        parts: list[str],
    ) -> None:
        if action in ("tog_en", "tog_diar", "tog_hist"):
            s = self._api.get_settings_snapshot()
            if action == "tog_en":
                nxt = not bool(s.get("tg_whisper_enabled", True))
                self._api.update_settings({"tg_whisper_enabled": nxt})
                answer_callback_query(token, cq_id, f"Приём голосовых: {'Вкл' if nxt else 'Выкл'}")
            elif action == "tog_diar":
                nxt = not bool(s.get("tg_whisper_diarize", False))
                self._api.update_settings({"tg_whisper_diarize": nxt})
                answer_callback_query(token, cq_id, f"Диаризация в TG: {'Вкл' if nxt else 'Выкл'}")
            else:
                nxt = not bool(s.get("tg_whisper_save_history", True))
                self._api.update_settings({"tg_whisper_save_history": nxt})
                answer_callback_query(token, cq_id, f"Сохранять в историю: {'Вкл' if nxt else 'Выкл'}")
            body, markup = self._render_whisper_screen()
            self._edit_or_send_panel(token, chat_id, effective_msg_id, body, markup)
            return

        wid = parts[2] if len(parts) > 2 else ""
        if action in ("txt", "srt"):
            answer_callback_query(token, cq_id, f"Отправляю .{action}...")
            res = self._send_whisper_export_doc(token, chat_id, wid, action)
            if not res.get("ok"):
                send_telegram_message(token, chat_id, f"❌ {res.get('error', 'Ошибка отправки файла')}")
            return

        if action == "spk":
            with self._lock:
                entry = self._whisper_cache.get(wid)
            if not entry:
                answer_callback_query(token, cq_id, "Запись уже устарела в кэше", show_alert=True)
                return
            answer_callback_query(token, cq_id, "Перезапускаю с разделением по спикерам...")
            job: dict[str, Any] = {
                "token": token,
                "chat_id": chat_id,
                "reply_to": effective_msg_id,
                "file_id": entry["file_id"],
                "ext": entry["ext"],
                "duration": float((entry.get("item") or {}).get("duration") or 0.0),
                "title": entry["title"],
                "language": entry.get("language"),
                "diarize": True,
                "reply_mode": "text",
                "save_history": bool(entry.get("save_history", True)),
                "force_device": "cpu" if self._api.get_render_status().get("running") else None,
                "replace_item_id": (entry.get("item") or {}).get("id"),
                "status_msg_id": None,
            }
            self._enqueue_whisper_job(job)
            return

        if action in ("cpu", "def", "drop"):
            with self._lock:
                job = self._whisper_pending.pop(wid, None)
            if not job:
                answer_callback_query(token, cq_id, "Запрос уже обработан")
                return
            if action == "drop":
                answer_callback_query(token, cq_id, "Отменено")
                if effective_msg_id:
                    edit_telegram_message(token, chat_id, effective_msg_id, "❌ Расшифровка отменена.")
                return
            if action == "def":
                if not self._api.get_render_status().get("running"):
                    answer_callback_query(token, cq_id, "Рендер уже завершён, запускаю...")
                    job["status_msg_id"] = effective_msg_id
                    if effective_msg_id:
                        edit_telegram_message(token, chat_id, effective_msg_id, "⬇️ Скачиваю аудио...")
                    self._enqueue_whisper_job(job)
                    return
                with self._lock:
                    if len(self._whisper_deferred) >= 20:
                        answer_callback_query(
                            token,
                            cq_id,
                            "Очередь отложенных расшифровок переполнена (макс. 20)",
                            show_alert=True,
                        )
                        return
                    self._whisper_deferred.append(job)
                    pos = len(self._whisper_deferred)
                if not self._api.get_render_status().get("running"):
                    answer_callback_query(token, cq_id, "Рендер завершился, запускаю...")
                    self.on_render_finished()
                    return
                answer_callback_query(token, cq_id, "Отложено до конца рендера")
                if effective_msg_id:
                    edit_telegram_message(
                        token,
                        chat_id,
                        effective_msg_id,
                        f"⏳ Расшифровка отложена (#{pos}) до завершения рендера.",
                    )
                return
            # action == "cpu"
            answer_callback_query(token, cq_id, "Запускаю на CPU...")
            job["force_device"] = "cpu"
            job["status_msg_id"] = effective_msg_id
            if effective_msg_id:
                edit_telegram_message(token, chat_id, effective_msg_id, "⬇️ Скачиваю аудио (CPU)...")
            self._enqueue_whisper_job(job)
            return

    # ------------------------------------------------------------------
    # Telegram Image Upscale: Reception, Queue & Document Delivery
    # ------------------------------------------------------------------
    @staticmethod
    def _extract_image_info(msg: dict[str, Any]) -> dict[str, Any] | None:
        if not isinstance(msg, dict):
            return None
        photos = msg.get("photo")
        if isinstance(photos, list) and photos:
            valid = [p for p in photos if isinstance(p, dict) and p.get("file_id")]
            if valid:
                best = max(
                    valid,
                    key=lambda p: (
                        int(p.get("width") or 0) * int(p.get("height") or 0),
                        int(p.get("file_size") or 0),
                    ),
                )
                return {
                    "kind": "photo",
                    "file_id": str(best.get("file_id") or ""),
                    "file_size": int(best.get("file_size") or 0),
                    "width": int(best.get("width") or 0),
                    "height": int(best.get("height") or 0),
                    "ext": ".jpg",
                    "stem": f"photo_{datetime.now().strftime('%Y%m%d_%H%M%S')}",
                }
        doc = msg.get("document")
        if isinstance(doc, dict) and doc.get("file_id"):
            fname = str(doc.get("file_name") or "").strip()
            ext = Path(fname).suffix.lower() if fname else ""
            mime = str(doc.get("mime_type") or "").strip().lower()
            if ext in MEDIA_EXTENSIONS:
                return None
            if ext not in IMAGE_EXTENSIONS:
                if mime in _IMAGE_MIME_TO_EXT:
                    ext = _IMAGE_MIME_TO_EXT[mime]
                else:
                    return None
            stem = Path(fname).stem if fname else f"image_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
            return {
                "kind": "document",
                "file_id": str(doc.get("file_id") or ""),
                "file_size": int(doc.get("file_size") or 0),
                "width": 0,
                "height": 0,
                "ext": ext,
                "stem": stem or f"image_{datetime.now().strftime('%Y%m%d_%H%M%S')}",
            }
        return None

    def _render_upscale_screen(self, banner: str = "") -> tuple[str, dict[str, Any]]:
        s = self._api.get_settings_snapshot()
        en = s.get("tg_upscale_enabled", True)
        mod_id = str(s.get("tg_upscale_model") or "auto")
        sc = str(s.get("tg_upscale_scale") or "4x")
        fmt = str(s.get("tg_upscale_format") or "PNG").upper()
        face = str(s.get("tg_upscale_face_restore") or "none").lower()
        during = str(s.get("tg_upscale_during_render") or "ask").lower()

        during_lbl = {
            "ask": "Спрашивать в чате",
            "defer": "После рендера",
            "cpu": "На CPU (ONNX)",
        }.get(during, "Спрашивать в чате")

        upscaler = getattr(self._api, "_upscaler", None)
        installed_models = upscaler.list_installed_upscale_models() if upscaler else []
        resolved_auto = (
            upscaler.resolve_available_upscale_model(mod_id) if upscaler else None
        )
        mod_lbl = TG_UPSCALE_MODEL_LABELS.get(mod_id, mod_id)
        if mod_id == "auto" and resolved_auto:
            mod_detail = f"Авто ({resolved_auto['name']})"
        elif resolved_auto:
            mod_detail = resolved_auto["name"]
        elif not installed_models:
            mod_detail = "⚠️ нет скачанных моделей"
        else:
            mod_detail = mod_lbl

        face_lbl = TG_UPSCALE_FACE_LABELS.get(face, face)
        with self._lock:
            q_len = self._upscale_queue.qsize() + self._upscale_active_count
            def_len = len(self._upscale_deferred)

        lines = [
            f"{banner}✨ <b>Апскейл картинок (Telegram)</b>",
            f"Модель: <b>{escape_html(mod_detail)}</b>",
            f"Масштаб: <b>{escape_html(sc)}</b> · Формат файла: <b>{escape_html(fmt)}</b>",
            f"Восстановление лиц: <b>{escape_html(face_lbl)}</b>",
            f"В очереди: <b>{q_len}</b>" + (f" · Отложено: <b>{def_len}</b>" if def_len else ""),
            f"При рендере Blender: <b>{during_lbl}</b>",
            "",
            "Просто отправь фото или картинку файлом (до 20 МБ), и бот вернёт апскейл файлом без сжатия.",
            "Подписи-модификаторы: <code>2x</code>, <code>4x</code>, <code>kandinsky</code>, <code>ultra</code>, <code>art</code>, <code>jpg</code>, <code>webp</code>, <code>face</code>, <code>seamless</code>.",
        ]
        rows = [
            [
                {
                    "text": f"Приём картинок: {'✅ Вкл' if en else '⬜ Выкл'}",
                    "callback_data": "tu:tog_en",
                }
            ],
            [
                {"text": f"Модель: {mod_lbl}", "callback_data": "tu:cyc_mod"},
                {"text": f"Масштаб: {sc}", "callback_data": "tu:cyc_sc"},
            ],
            [
                {"text": f"Формат: {fmt}", "callback_data": "tu:cyc_fmt"},
                {"text": f"Лица: {face_lbl}", "callback_data": "tu:cyc_face"},
            ],
            [
                {"text": f"При рендере: {during_lbl}", "callback_data": "tu:cyc_ren"},
            ],
            [{"text": "🏠 Пульт", "callback_data": "m:main"}],
        ]
        return "\n".join(lines), {"inline_keyboard": rows}

    def _handle_image_message(self, token: str, chat_id: str, msg: dict[str, Any]) -> None:
        info = self._extract_image_info(msg)
        if not info or not info.get("file_id"):
            return
        reply_to = msg.get("message_id")
        s = self._api.get_settings_snapshot()
        if not s.get("tg_upscale_enabled", True):
            send_telegram_message(
                token,
                chat_id,
                "Апскейл картинок в Telegram выключен в настройках. Включить можно через /upscale.",
                reply_to_message_id=reply_to,
            )
            return

        fsize = int(info.get("file_size") or 0)
        if fsize > MAX_TG_DOWNLOAD_BYTES:
            mb = round(fsize / (1024 * 1024), 1)
            send_telegram_message(
                token,
                chat_id,
                f"❌ Файл слишком большой ({mb} МБ). Telegram Bot API позволяет скачивать файлы до 20 МБ.",
                reply_to_message_id=reply_to,
            )
            return

        upscaler = getattr(self._api, "_upscaler", None)
        if upscaler is None:
            send_telegram_message(
                token,
                chat_id,
                "❌ Сервис апскейла недоступен.",
                reply_to_message_id=reply_to,
            )
            return

        mods = parse_upscale_caption_modifiers(str(msg.get("caption") or ""))
        req_model = mods["model_id"] or str(s.get("tg_upscale_model") or "auto")
        scale_mode = mods["scale_mode"] or str(s.get("tg_upscale_scale") or "4x")
        out_format = mods["out_format"] or str(s.get("tg_upscale_format") or "PNG")
        face_restore = (
            mods["face_restore"]
            if mods["face_restore"] is not None
            else str(s.get("tg_upscale_face_restore") or "none")
        )
        if not upscaler.list_installed_upscale_models():
            send_telegram_message(
                token,
                chat_id,
                "❌ На ПК не скачана ни одна модель апскейла. Открой вкладку «Апскейл» в MultiTool и скачай модель.",
                reply_to_message_id=reply_to,
            )
            return

        job: dict[str, Any] = {
            "token": token,
            "chat_id": chat_id,
            "reply_to": reply_to,
            "file_id": info["file_id"],
            "ext": info["ext"],
            "stem": info["stem"],
            "model_id": req_model,
            "scale_mode": scale_mode,
            "out_format": out_format,
            "face_restore": face_restore,
            "seamless": bool(mods["seamless"]),
            "force_device": None,
            "status_msg_id": None,
        }

        render_running = bool(self._api.get_render_status().get("running"))
        if render_running:
            policy = str(s.get("tg_upscale_during_render") or "ask").lower()
            if policy == "ask":
                uid = uuid.uuid4().hex[:8]
                with self._lock:
                    if len(self._upscale_pending) >= 20:
                        self._upscale_pending.popitem(last=False)
                    self._upscale_pending[uid] = job
                send_telegram_message(
                    token,
                    chat_id,
                    "🎨 Сейчас идёт рендер Blender. Как обработать апскейл этой картинки?",
                    reply_to_message_id=reply_to,
                    reply_markup={
                        "inline_keyboard": [
                            [
                                {"text": "🖥 На CPU (ONNX)", "callback_data": f"tu:cpu:{uid}"},
                                {"text": "⏳ После рендера", "callback_data": f"tu:def:{uid}"},
                            ],
                            [{"text": "❌ Отмена", "callback_data": f"tu:drop:{uid}"}],
                        ]
                    },
                )
                return
            if policy == "defer":
                with self._lock:
                    if len(self._upscale_deferred) >= 20:
                        send_telegram_message(
                            token,
                            chat_id,
                            "❌ Очередь отложенного апскейла переполнена (макс. 20).",
                            reply_to_message_id=reply_to,
                        )
                        return
                    self._upscale_deferred.append(job)
                    pos = len(self._upscale_deferred)
                if not self._api.get_render_status().get("running"):
                    self.on_render_finished()
                    return
                send_telegram_message(
                    token,
                    chat_id,
                    f"⏳ Идёт рендер Blender. Апскейл отложен (#{pos}) и запустится автоматически после завершения.",
                    reply_to_message_id=reply_to,
                )
                return
            job["force_device"] = "cpu"

        self._enqueue_upscale_job(job)

    def _enqueue_upscale_job(self, job: dict[str, Any]) -> bool:
        token = job["token"]
        chat_id = job["chat_id"]
        sc_hint = str(job.get("scale_mode") or "4x")

        with self._lock:
            pending_ahead = self._upscale_queue.qsize() + self._upscale_active_count
        if job.get("status_msg_id") is None:
            status_txt = (
                f"⏳ Картинка в очереди на апскейл {sc_hint} (#{pending_ahead + 1})..."
                if pending_ahead > 0
                else f"⬇️ Скачиваю картинку для апскейла {sc_hint}..."
            )
            res = send_telegram_message(
                token,
                chat_id,
                status_txt,
                reply_to_message_id=job.get("reply_to"),
            )
            if res.get("ok") and isinstance(res.get("result"), dict):
                job["status_msg_id"] = res["result"].get("message_id")

        try:
            self._upscale_queue.put_nowait(job)
            return True
        except queue.Full:
            if job.get("status_msg_id"):
                edit_telegram_message(
                    token,
                    chat_id,
                    int(job["status_msg_id"]),
                    "❌ Очередь апскейла переполнена (макс. 20). Попробуй позже.",
                )
            return False

    def _tg_upscale_worker_loop(
        self,
        stop_event: threading.Event,
        uq: queue.Queue[dict[str, Any] | None],
    ) -> None:
        while not stop_event.is_set():
            try:
                job = uq.get(timeout=0.5)
            except queue.Empty:
                continue
            if job is None or stop_event.is_set():
                break
            with self._lock:
                self._upscale_active_count += 1
            try:
                self._process_upscale_job(job, stop_event)
            except Exception as exc:
                if not stop_event.is_set():
                    msg_id = job.get("status_msg_id")
                    if msg_id:
                        edit_telegram_message(
                            job["token"],
                            job["chat_id"],
                            int(msg_id),
                            f"❌ Ошибка апскейла: {escape_html(str(exc))}",
                            parse_mode="HTML",
                        )
            finally:
                with self._lock:
                    self._upscale_active_count = max(0, self._upscale_active_count - 1)

    def _process_upscale_job(
        self, job: dict[str, Any], stop_event: threading.Event | None = None
    ) -> None:
        if stop_event is not None and stop_event.is_set():
            return
        token = job["token"]
        chat_id = job["chat_id"]
        status_msg_id = job.get("status_msg_id")
        ext = str(job.get("ext") or ".png").lower()
        if ext not in IMAGE_EXTENSIONS:
            ext = ".png"

        file_info = get_telegram_file(token, job["file_id"])
        if stop_event is not None and stop_event.is_set():
            return
        if not file_info.get("ok"):
            err = str(file_info.get("error") or "Не удалось получить файл от Telegram")
            if status_msg_id:
                edit_telegram_message(token, chat_id, int(status_msg_id), f"❌ {err}")
            return
        if int(file_info.get("file_size") or 0) > MAX_TG_DOWNLOAD_BYTES:
            if status_msg_id:
                edit_telegram_message(
                    token,
                    chat_id,
                    int(status_msg_id),
                    "❌ Файл превышает лимит Telegram Bot API (20 МБ).",
                )
            return

        UPSCALE_PREVIEW_DIR.mkdir(parents=True, exist_ok=True)
        job_dir = UPSCALE_PREVIEW_DIR / f"tg_up_{uuid.uuid4().hex[:12]}"
        job_dir.mkdir(parents=True, exist_ok=True)
        src_tmp = job_dir / f"in{ext}"
        try:
            dl = download_telegram_file(
                token,
                file_info["file_path"],
                src_tmp,
                max_bytes=MAX_TG_DOWNLOAD_BYTES,
            )
            if stop_event is not None and stop_event.is_set():
                return
            if not dl.get("ok"):
                err = str(dl.get("error") or "Ошибка скачивания картинки")
                if status_msg_id:
                    edit_telegram_message(token, chat_id, int(status_msg_id), f"❌ {err}")
                return

            upscaler = getattr(self._api, "_upscaler", None)
            if upscaler is None:
                if status_msg_id:
                    edit_telegram_message(token, chat_id, int(status_msg_id), "❌ Сервис апскейла недоступен.")
                return

            dev = str(job.get("force_device") or "auto").lower()
            resolved_meta = upscaler.resolve_available_upscale_model(
                str(job.get("model_id") or "auto"),
                prefer_onnx=(dev == "cpu"),
                allow_fallback=(str(job.get("model_id") or "auto") == "auto" or dev == "cpu"),
            )
            model_display = resolved_meta["name"] if resolved_meta else str(job.get("model_id") or "auto")
            scale_mode = str(job.get("scale_mode") or "4x")
            dev_hint = "CPU" if dev == "cpu" else "GPU/Auto"

            if status_msg_id:
                edit_telegram_message(
                    token,
                    chat_id,
                    int(status_msg_id),
                    f"✨ Апскейл {scale_mode} ({model_display}, {dev_hint})...",
                )

            last_prog_ts = [time.monotonic()]

            def _on_progress(done_t: int, tot_t: int, msg_text: str) -> None:
                if not status_msg_id or (stop_event is not None and stop_event.is_set()):
                    return
                now = time.monotonic()
                if tot_t > 1 and (now - last_prog_ts[0]) >= 3.5:
                    last_prog_ts[0] = now
                    edit_telegram_message(
                        token,
                        chat_id,
                        int(status_msg_id),
                        f"✨ Апскейл {scale_mode} ({model_display}): {msg_text}...",
                    )

            up_res = upscaler.upscale_external_file(
                src_tmp,
                job_dir,
                output_stem=str(job.get("stem") or "upscaled"),
                model_id=str(job.get("model_id") or "auto"),
                scale_mode=scale_mode,
                out_format=str(job.get("out_format") or "PNG"),
                face_restore=str(job.get("face_restore") or "none"),
                device=dev,
                seamless=bool(job.get("seamless", False)),
                max_output_bytes=MAX_DOC_BYTES,
                cancel_event=stop_event,
                on_progress=_on_progress,
            )

            if stop_event is not None and stop_event.is_set():
                return

            if not up_res.get("ok"):
                err = str(up_res.get("error") or "Не удалось выполнить апскейл")
                if status_msg_id:
                    edit_telegram_message(token, chat_id, int(status_msg_id), f"❌ {err}")
                return

            out_file = Path(str(up_res["output_path"]))
            if not out_file.is_file():
                if status_msg_id:
                    edit_telegram_message(token, chat_id, int(status_msg_id), "❌ Файл результата не найден")
                return

            if int(up_res.get("size_bytes") or 0) > MAX_DOC_BYTES:
                if status_msg_id:
                    edit_telegram_message(
                        token,
                        chat_id,
                        int(status_msg_id),
                        f"❌ Результат ({up_res.get('size_label', '')}) превышает лимит Telegram (50 МБ). Попробуй подпись <code>2x</code> или <code>jpg</code>.",
                        parse_mode="HTML",
                    )
                return

            if status_msg_id:
                edit_telegram_message(
                    token,
                    chat_id,
                    int(status_msg_id),
                    f"⬆️ Отправляю файл ({up_res.get('size_label', '')})...",
                )

            uid = uuid.uuid4().hex[:8]
            with self._lock:
                if len(self._upscale_cache) >= 30:
                    self._upscale_cache.popitem(last=False)
                self._upscale_cache[uid] = {
                    "file_id": job["file_id"],
                    "ext": ext,
                    "stem": job.get("stem") or "upscaled",
                    "model_id": job.get("model_id") or "auto",
                    "scale_mode": up_res.get("scale_mode") or scale_mode,
                    "out_format": job.get("out_format") or "PNG",
                    "face_restore": job.get("face_restore") or "none",
                    "seamless": bool(job.get("seamless", False)),
                }

            eff_scale = str(up_res.get("scale_mode") or scale_mode)
            alt_scale = "2x" if eff_scale == "4x" else "4x"
            btn_row: list[dict[str, str]] = [
                {"text": f"🔍 Сделать {alt_scale}", "callback_data": f"tu:re:{uid}:{alt_scale}"}
            ]
            if str(job.get("face_restore") or "none") in ("", "none") and upscaler.list_installed_face_models():
                btn_row.append({"text": "👤 + Лица", "callback_data": f"tu:face:{uid}"})
            btn_row.append({"text": "⚙ Апскейл", "callback_data": "m:open_upscale"})
            kb = {"inline_keyboard": [btn_row]}

            cap_lines = [
                f"✨ <b>Апскейл {escape_html(eff_scale)}</b> · {escape_html(up_res.get('model_name', ''))}",
                f"<code>{up_res['src_width']}x{up_res['src_height']} -> {up_res['width']}x{up_res['height']}</code> · {escape_html(up_res.get('size_label', ''))} · {up_res.get('elapsed', 0)}с",
            ]
            if int(up_res.get("faces_restored") or 0) > 0:
                cap_lines.append(f"Восстановлено лиц: {up_res['faces_restored']}")
            if up_res.get("fallback_note"):
                cap_lines.append(f"<i>{escape_html(up_res['fallback_note'])}</i>")

            send_res = send_telegram_document(
                token,
                chat_id,
                out_file,
                caption="\n".join(cap_lines),
                reply_markup=kb,
                parse_mode="HTML",
                reply_to_message_id=job.get("reply_to"),
            )
            if send_res.get("ok"):
                if status_msg_id:
                    delete_telegram_message(token, chat_id, int(status_msg_id))
            else:
                err = str(send_res.get("error") or "Не удалось отправить файл в Telegram")
                if status_msg_id:
                    edit_telegram_message(token, chat_id, int(status_msg_id), f"❌ {err}")
        finally:
            try:
                shutil.rmtree(job_dir, ignore_errors=True)
            except OSError:
                pass

    def _handle_upscale_callback(
        self,
        token: str,
        chat_id: str,
        cq_id: str,
        effective_msg_id: int | None,
        action: str,
        parts: list[str],
    ) -> None:
        if action in ("tog_en", "cyc_mod", "cyc_sc", "cyc_fmt", "cyc_face", "cyc_ren"):
            s = self._api.get_settings_snapshot()
            upscaler = getattr(self._api, "_upscaler", None)
            if action == "tog_en":
                nxt = not bool(s.get("tg_upscale_enabled", True))
                self._api.update_settings({"tg_upscale_enabled": nxt})
                answer_callback_query(token, cq_id, f"Приём картинок: {'Вкл' if nxt else 'Выкл'}")
            elif action == "cyc_mod":
                installed_ids = [m["id"] for m in (upscaler.list_installed_upscale_models() if upscaler else [])]
                cycle = ["auto"] + installed_ids if installed_ids else ["auto"]
                cur = str(s.get("tg_upscale_model") or "auto")
                nxt = cycle[(cycle.index(cur) + 1) % len(cycle)] if cur in cycle else "auto"
                self._api.update_settings({"tg_upscale_model": nxt})
                answer_callback_query(token, cq_id, f"Модель: {TG_UPSCALE_MODEL_LABELS.get(nxt, nxt)}")
            elif action == "cyc_sc":
                cur = str(s.get("tg_upscale_scale") or "4x")
                nxt = "2x" if cur == "4x" else "4x"
                self._api.update_settings({"tg_upscale_scale": nxt})
                answer_callback_query(token, cq_id, f"Масштаб: {nxt}")
            elif action == "cyc_fmt":
                cur = str(s.get("tg_upscale_format") or "PNG").upper()
                nxt = (
                    TG_UPSCALE_FMT_CYCLE[(TG_UPSCALE_FMT_CYCLE.index(cur) + 1) % len(TG_UPSCALE_FMT_CYCLE)]
                    if cur in TG_UPSCALE_FMT_CYCLE
                    else "PNG"
                )
                self._api.update_settings({"tg_upscale_format": nxt})
                answer_callback_query(token, cq_id, f"Формат: {nxt}")
            elif action == "cyc_face":
                inst_faces = [m["id"] for m in (upscaler.list_installed_face_models() if upscaler else [])]
                cycle = ["none"] + inst_faces
                cur = str(s.get("tg_upscale_face_restore") or "none").lower()
                nxt = cycle[(cycle.index(cur) + 1) % len(cycle)] if cur in cycle else "none"
                self._api.update_settings({"tg_upscale_face_restore": nxt})
                answer_callback_query(token, cq_id, f"Лица: {TG_UPSCALE_FACE_LABELS.get(nxt, nxt)}")
            else:
                cur = str(s.get("tg_upscale_during_render") or "ask").lower()
                nxt = (
                    TG_UPSCALE_RENDER_CYCLE[
                        (TG_UPSCALE_RENDER_CYCLE.index(cur) + 1) % len(TG_UPSCALE_RENDER_CYCLE)
                    ]
                    if cur in TG_UPSCALE_RENDER_CYCLE
                    else "ask"
                )
                self._api.update_settings({"tg_upscale_during_render": nxt})
                lbl = {"ask": "Спрашивать", "defer": "После рендера", "cpu": "На CPU"}[nxt]
                answer_callback_query(token, cq_id, f"При рендере: {lbl}")
            body, markup = self._render_upscale_screen()
            self._edit_or_send_panel(token, chat_id, effective_msg_id, body, markup)
            return

        uid = parts[2] if len(parts) > 2 else ""
        if action in ("re", "face"):
            with self._lock:
                entry = self._upscale_cache.get(uid)
            if not entry:
                answer_callback_query(token, cq_id, "Запись устарела в кэше. Отправь картинку заново.", show_alert=True)
                return
            new_scale = parts[3] if (action == "re" and len(parts) > 3 and parts[3] in ("2x", "4x")) else entry["scale_mode"]
            new_face = "auto" if action == "face" else entry["face_restore"]
            answer_callback_query(
                token,
                cq_id,
                "Перезапускаю с восстановлением лиц..." if action == "face" else f"Делаю апскейл {new_scale}...",
            )
            job: dict[str, Any] = {
                "token": token,
                "chat_id": chat_id,
                "reply_to": effective_msg_id,
                "file_id": entry["file_id"],
                "ext": entry["ext"],
                "stem": entry["stem"],
                "model_id": entry["model_id"],
                "scale_mode": new_scale,
                "out_format": entry["out_format"],
                "face_restore": new_face,
                "seamless": bool(entry.get("seamless", False)),
                "force_device": "cpu" if self._api.get_render_status().get("running") else None,
                "status_msg_id": None,
            }
            self._enqueue_upscale_job(job)
            return

        if action in ("cpu", "def", "drop"):
            with self._lock:
                job = self._upscale_pending.pop(uid, None)
            if not job:
                answer_callback_query(token, cq_id, "Запрос уже обработан")
                return
            if action == "drop":
                answer_callback_query(token, cq_id, "Отменено")
                if effective_msg_id:
                    edit_telegram_message(token, chat_id, effective_msg_id, "❌ Апскейл отменён.")
                return
            if action == "def":
                if not self._api.get_render_status().get("running"):
                    answer_callback_query(token, cq_id, "Рендер уже завершён, запускаю...")
                    job["status_msg_id"] = effective_msg_id
                    if effective_msg_id:
                        edit_telegram_message(token, chat_id, effective_msg_id, "⬇️ Скачиваю картинку...")
                    self._enqueue_upscale_job(job)
                    return
                with self._lock:
                    if len(self._upscale_deferred) >= 20:
                        answer_callback_query(
                            token,
                            cq_id,
                            "Очередь отложенного апскейла переполнена (макс. 20)",
                            show_alert=True,
                        )
                        return
                    self._upscale_deferred.append(job)
                    pos = len(self._upscale_deferred)
                if not self._api.get_render_status().get("running"):
                    answer_callback_query(token, cq_id, "Рендер завершился, запускаю...")
                    self.on_render_finished()
                    return
                answer_callback_query(token, cq_id, "Отложено до конца рендера")
                if effective_msg_id:
                    edit_telegram_message(
                        token,
                        chat_id,
                        effective_msg_id,
                        f"⏳ Апскейл отложен (#{pos}) до завершения рендера.",
                    )
                return
            # action == "cpu"
            answer_callback_query(token, cq_id, "Запускаю на CPU (ONNX)...")
            job["force_device"] = "cpu"
            job["status_msg_id"] = effective_msg_id
            if effective_msg_id:
                edit_telegram_message(token, chat_id, effective_msg_id, "⬇️ Скачиваю картинку (CPU)...")
            self._enqueue_upscale_job(job)
            return
