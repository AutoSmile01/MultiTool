"""Thin JS-API facade for pywebview coordinating Appearance, Render, Transcriber, and Telegram services."""
from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

import webview

from .config import (
    DEFAULT_OUTPUT_DIR,
    DEFAULT_SETTINGS,
    DEFAULT_TRANSCRIPTS_DIR,
    FONTS_DIR,
    THEMES_DIR,
    ensure_directories,
    load_settings,
    sanitize_filename,
    save_settings,
)
from .hotkey_manager import HotkeyManager
from .media_utils import AUDIO_EXTENSIONS, IMAGE_EXTENSIONS, VIDEO_EXTENSIONS
from .render_domain import sanitize_settings_patch
from .services.appearance_service import AppearanceService
from .services.converter_service import ConverterService
from .services.render_service import RenderService
from .services.transcriber_service import MEDIA_EXTENSIONS, TranscriberService
from .services.upscaler_service import UpscalerService
from .services.viewer_service import ViewerService
from .system_utils import is_autostart_enabled, set_autostart
from .telegram_bot import TelegramRemoteBot
from .telegram_notifier import (
    detect_telegram_chat_id,
    send_telegram_message,
    set_chat_menu_button,
)
from .transcriber import AVAILABLE_MODELS
from .tunnel import CloudflareTunnelManager
from .webapp_server import MiniAppServer
from .window_utils import (
    WindowEventDispatcher,
    apply_window_icon,
    bring_window_to_front,
    copy_text_to_clipboard,
    get_file_dialog_type,
    get_theme_background_color,
    release_allocated_icons,
)

__all__ = ["MEDIA_EXTENSIONS", "MultiToolAPI", "JSBridgeFacade"]

# Explicit whitelist of methods exposed to pywebview JS (`window.pywebview.api`)
_JS_EXPOSED_METHODS: tuple[str, ...] = (
    # App / settings / appearance
    "open_settings_window",
    "close_settings_window",
    "get_initial_state",
    "get_settings_initial_state",
    "update_settings",
    "reset_settings",
    "reset_window_size",
    "open_folder",
    "get_themes",
    "reload_themes",
    "import_theme",
    "get_fonts",
    "upload_font",
    "delete_font",
    "copy_to_clipboard",
    # Render Queue
    "refresh_blender_installations",
    "pick_blender_exe",
    "pick_output_base_dir",
    "reset_output_base_dir",
    "pick_scene_output_dir",
    "pick_blend_file",
    "load_blend_project",
    "save_project_scenes",
    "delete_recent_project",
    "apply_base_folder_to_scenes",
    "start_render",
    "toggle_pause",
    "stop_render",
    "get_render_status",
    "cancel_pc_shutdown",
    "check_scene_frames",
    "render_specific_frames",
    # Telegram / Mini App
    "pick_telegram_projects_dir",
    "clear_telegram_projects_dir",
    "telegram_detect_chat_id",
    "telegram_send_test",
    "get_telegram_bot_status",
    "get_miniapp_status",
    "restart_miniapp_tunnel",
    # Voice Transcriber
    "list_devices",
    "apply_replacements_to_open_text",
    "apply_replacements_to_item",
    "pick_save_dir",
    "reset_save_dir",
    "clear_temp_recordings",
    "start_recording",
    "pause_recording",
    "cancel_recording",
    "get_recording_status",
    "stop_recording_and_transcribe",
    "pick_media_file",
    "transcribe_file_path",
    "cancel_transcription",
    "get_history_item",
    "update_transcript",
    "rename_speaker",
    "delete_history_item",
    "save_to_default_folder",
    "export_transcript",
    # Viewer / Lookdev
    "get_viewer_server_info",
    "viewer_inspect_image",
    "viewer_pick_image",
    "viewer_load_sequence",
    "viewer_pick_sequence_folder",
    "viewer_pick_sequence_file",
    # Converter
    "converter_get_bg_model_status",
    "converter_download_bg_model",
    "converter_cancel_bg_model_download",
    "converter_pick_images",
    "converter_inspect_images",
    "converter_extract_palette",
    "converter_pick_output_dir",
    "converter_start_image_batch",
    "converter_cancel_image_batch",
    "converter_pick_sequence_folder",
    "converter_pick_video_file",
    "converter_inspect_video_source",
    "converter_start_video_job",
    "converter_cancel_video_job",
    "converter_pick_audio_files",
    "converter_inspect_audio_files",
    "converter_start_audio_batch",
    "converter_cancel_audio_batch",
    # Upscaler (F-03)
    "upscaler_get_models_status",
    "upscaler_download_model",
    "upscaler_cancel_model_download",
    "upscaler_delete_model",
    "upscaler_pick_images",
    "upscaler_pick_folder",
    "upscaler_inspect_images",
    "upscaler_pick_output_dir",
    "upscaler_start_batch",
    "upscaler_cancel_batch",
    "upscaler_save_result",
    "upscaler_save_all_results",
    "upscaler_clear_staged",
    # Global DnD
    "handle_dropped_paths",
)


class JSBridgeFacade:
    """Minimal pywebview JS API wrapper exposing only whitelisted user-facing methods."""

    def __init__(self, api: "MultiToolAPI") -> None:
        self._api = api
        for method_name in _JS_EXPOSED_METHODS:
            bound = getattr(api, method_name, None)
            if callable(bound):
                setattr(self, method_name, bound)


class MultiToolAPI:
    def __init__(
        self,
        *,
        started_minimized: bool = False,
        initial_settings: dict[str, Any] | None = None,
    ) -> None:
        ensure_directories()
        self._window: webview.Window | None = None
        self._settings_window: webview.Window | None = None
        self._settings_win_lock = threading.Lock()
        self._tray: Any = None
        self._started_minimized = bool(started_minimized)
        self._web_url: str = ""
        self._state_lock = threading.RLock()
        self._shutdown_lock = threading.Lock()
        self._shutdown_done = False
        self._emit_dispatcher = WindowEventDispatcher()

        self._settings: dict[str, Any] = (
            dict(initial_settings) if isinstance(initial_settings, dict) else load_settings()
        )
        self._settings["autostart_windows"] = is_autostart_enabled()

        # Domain services
        self._appearance = AppearanceService()
        self._render = RenderService(self)
        self._transcriber = TranscriberService(self)
        self._viewer = ViewerService(self)
        self._converter = ConverterService(self)
        self._upscaler = UpscalerService(self)

        # Telegram remote control + Mini App HTTP server + Cloudflare Quick Tunnel
        self._tg_bot = TelegramRemoteBot(self)
        self._webapp_server = MiniAppServer(self)
        self._tunnel = CloudflareTunnelManager(
            on_state_change=self._on_tunnel_state_change,
            on_url_ready=self._on_tunnel_url_ready,
        )
        self._last_menu_signature: tuple[str, str, str] = ("", "", "")

        self._configure_telegram_bot(
            notify_startup=bool(
                self._started_minimized and self._settings.get("telegram_notify_on_startup", False)
            )
        )
        self._configure_miniapp()

        self._hotkey = HotkeyManager(
            self._on_global_hotkey,
            dictation_callback=self._on_dictation_hotkey,
            dictation_cancel_callback=self._on_dictation_cancel_hotkey,
        )
        self._apply_hotkeys_from_settings(self._settings, emit_errors=False)
        self.js_facade = JSBridgeFacade(self)

    # ------------------------------------------------------------------
    # Window & Tray Binding
    # ------------------------------------------------------------------
    def bind_window(self, window: webview.Window) -> None:
        self._window = window

    def mark_window_ready(self, window: webview.Window) -> None:
        self._emit_dispatcher.mark_ready(window)

    def mark_window_closed(self, window: webview.Window) -> None:
        self._emit_dispatcher.mark_closed(window)

    def bind_tray(self, tray: Any) -> None:
        self._tray = tray

    def set_web_url(self, url: str) -> None:
        self._web_url = url

    def should_close_to_tray(self) -> bool:
        return bool(self.get_settings_snapshot().get("close_to_tray", False))

    def _dialog_owner(self) -> webview.Window | None:
        return self._settings_window or self._window

    def _emit(self, event_name: str, payload: dict[str, Any], target: str = "main") -> None:
        windows: list[webview.Window] = []
        if target in ("main", "all") and self._window is not None:
            windows.append(self._window)
        if target in ("settings", "all") and self._settings_window is not None:
            windows.append(self._settings_window)
        for win in windows:
            self._emit_dispatcher.enqueue(win, event_name, payload)

    def _on_global_hotkey(self) -> None:
        if self._transcriber.is_dictation_active():
            return
        status = self._transcriber.get_recording_status()
        if status.get("recording"):
            self._emit("hotkey_stop", {})
        elif not self._transcriber.is_transcribing():
            self._emit("hotkey_start", {})

    def _on_dictation_hotkey(self) -> None:
        self._transcriber.toggle_dictation()

    def _on_dictation_cancel_hotkey(self) -> None:
        self._transcriber.cancel_dictation()

    def set_dictation_cancel_hotkey(self, active: bool) -> bool:
        return self._hotkey.set_dictation_cancel_active(active)

    def _apply_hotkeys_from_settings(
        self,
        snapshot: dict[str, Any],
        *,
        patch_keys: set[str] | None = None,
        emit_errors: bool = True,
    ) -> dict[str, Any]:
        hk_res = self._hotkey.configure_all(
            record_enabled=bool(snapshot.get("hotkey_enabled")),
            record_combo=str(snapshot.get("hotkey_combo", "ctrl+alt+r")),
            dictation_enabled=bool(snapshot.get("dictation_enabled")),
            dictation_combo=str(snapshot.get("dictation_hotkey", "ctrl+alt+space")),
        )
        if hk_res.get("ok"):
            return snapshot

        changed = False
        if hk_res.get("collision"):
            # Disable whichever hotkey was just enabled (or dictation by default) and re-apply
            if patch_keys and ("hotkey_enabled" in patch_keys or "hotkey_combo" in patch_keys) and "dictation_enabled" not in patch_keys:
                snapshot["hotkey_enabled"] = False
            else:
                snapshot["dictation_enabled"] = False
            changed = True
            self._hotkey.configure_all(
                record_enabled=bool(snapshot.get("hotkey_enabled")),
                record_combo=str(snapshot.get("hotkey_combo", "ctrl+alt+r")),
                dictation_enabled=bool(snapshot.get("dictation_enabled")),
                dictation_combo=str(snapshot.get("dictation_hotkey", "ctrl+alt+space")),
            )
        else:
            rec_st = hk_res.get("record") or {}
            dict_st = hk_res.get("dictation") or {}
            if snapshot.get("hotkey_enabled") and not rec_st.get("ok", True):
                snapshot["hotkey_enabled"] = False
                changed = True
            if snapshot.get("dictation_enabled") and not dict_st.get("ok", True):
                snapshot["dictation_enabled"] = False
                changed = True

        if changed:
            with self._state_lock:
                self._settings = save_settings({**self._settings, **snapshot})
                snapshot = dict(self._settings)
        if emit_errors:
            self._emit(
                "hotkey_error",
                {"error": hk_res.get("error") or "Некорректный хоткей"},
                target="all",
            )
        return snapshot

    # ------------------------------------------------------------------
    # Detached Native Settings Window
    # ------------------------------------------------------------------
    def open_settings_window(self, initial_tab: str = "") -> dict[str, Any]:
        tab = str(initial_tab or "").strip()
        with self._settings_win_lock:
            existing = self._settings_window
            if existing is not None:
                native = getattr(existing, "native", None)
                if native is None or not getattr(native, "IsDisposed", False):
                    bring_window_to_front(existing)
                    if tab:
                        self._emit("settings_focus_tab", {"tab": tab}, target="settings")
                    return {"ok": True, "reused": True}
                self._settings_window = None

            if not self._web_url:
                return {"ok": False, "error": "URL интерфейса не задан"}

            settings_hash = f"#settings:{tab}" if tab else "#settings"
            settings_url = f"{self._web_url}{settings_hash}"
            settings_title = "Настройки - MultiTool"
            bg_color = get_theme_background_color(self.get_settings_snapshot().get("theme"))
            win = webview.create_window(
                title=settings_title,
                url=settings_url,
                js_api=self.js_facade,
                width=840,
                height=660,
                min_size=(560, 460),
                background_color=bg_color,
                text_select=True,
            )
            if win is None:
                return {"ok": False, "error": "Не удалось создать окно настроек"}
            self._settings_window = win

            def on_before_show() -> None:
                apply_window_icon(win, settings_title, before_show=True)

            def on_shown() -> None:
                apply_window_icon(win, settings_title)

            def on_loaded() -> None:
                apply_window_icon(win, settings_title)
                self._emit_dispatcher.mark_ready(win)

            def on_closed() -> None:
                self._emit_dispatcher.mark_closed(win)
                with self._settings_win_lock:
                    if self._settings_window is win:
                        self._settings_window = None

            win.events.before_show += on_before_show
            win.events.shown += on_shown
            win.events.loaded += on_loaded
            win.events.closed += on_closed
            return {"ok": True}

    def close_settings_window(self) -> dict[str, Any]:
        with self._settings_win_lock:
            win = self._settings_window
            self._settings_window = None
        if win is not None:
            self._emit_dispatcher.mark_closed(win)
            try:
                win.destroy()
            except Exception:
                pass
        return {"ok": True}

    def shutdown(self) -> None:
        with self._shutdown_lock:
            if self._shutdown_done:
                return
            self._shutdown_done = True
        try:
            self._emit_dispatcher.stop()
        except Exception:
            pass
        try:
            self._tunnel.stop(emit_if_already_stopped=False)
        except Exception:
            pass
        try:
            self._webapp_server.stop()
        except Exception:
            pass
        try:
            self._tg_bot.stop()
        except Exception:
            pass
        try:
            self._render.shutdown()
        except Exception:
            pass
        try:
            self._hotkey.stop()
        except Exception:
            pass
        try:
            self._transcriber.shutdown()
        except Exception:
            pass
        try:
            self._viewer.shutdown()
        except Exception:
            pass
        try:
            self._converter.shutdown()
        except Exception:
            pass
        try:
            self._upscaler.shutdown()
        except Exception:
            pass
        self.close_settings_window()
        release_allocated_icons()

    # ------------------------------------------------------------------
    # Telegram & Mini App Coordination
    # ------------------------------------------------------------------
    def _configure_telegram_bot(self, *, notify_startup: bool = False) -> None:
        s = self.get_settings_snapshot()
        self._tg_bot.configure(
            enabled=bool(s.get("telegram_enabled")),
            remote_enabled=bool(s.get("telegram_remote_enabled", True)),
            token=str(s.get("telegram_bot_token") or ""),
            chat_id=str(s.get("telegram_chat_id") or ""),
            notify_startup=notify_startup,
        )

    def _sync_menu_button_async(self, token: str, chat_id: str, url: str | None) -> None:
        sig = (token, chat_id, str(url or ""))
        with self._state_lock:
            if sig == self._last_menu_signature:
                return
            self._last_menu_signature = sig

        def _worker() -> None:
            res = set_chat_menu_button(token, chat_id, text="Пульт", web_app_url=url)
            if not res.get("ok"):
                # Clear signature on transient error so next update can retry
                with self._state_lock:
                    if self._last_menu_signature == sig:
                        self._last_menu_signature = ("", "", "")

        threading.Thread(target=_worker, daemon=True, name="MultiTool-MenuBtnSync").start()

    def _on_tunnel_state_change(self, state: dict[str, Any]) -> None:
        if state.get("status") != "online":
            self._tg_bot.set_miniapp_url("")
        self._emit("miniapp_status", state, target="all")

    def _on_tunnel_url_ready(self, url: str) -> None:
        self._tg_bot.set_miniapp_url(url)
        s = self.get_settings_snapshot()
        token = str(s.get("telegram_bot_token") or "").strip()
        chat_id = str(s.get("telegram_chat_id") or "").strip()
        if token and chat_id:
            self._sync_menu_button_async(token, chat_id, url)

    def _configure_miniapp(
        self,
        *,
        reset_menu_if_disabled: bool = False,
        prev_token: str = "",
        prev_chat_id: str = "",
        force_restart_tunnel: bool = False,
    ) -> None:
        s = self.get_settings_snapshot()
        token = str(s.get("telegram_bot_token") or "").strip()
        chat_id = str(s.get("telegram_chat_id") or "").strip()
        cf_token = str(s.get("cloudflare_tunnel_token") or "").strip()
        cf_url = str(s.get("cloudflare_tunnel_url") or "").strip()
        want = bool(
            s.get("telegram_enabled")
            and s.get("telegram_remote_enabled", True)
            and s.get("telegram_miniapp_enabled", True)
            and token
            and chat_id
        )
        if want:
            port = self._webapp_server.start()
            cur = self._tunnel.get_state()
            if force_restart_tunnel or not self._tunnel.is_active_or_retrying():
                self._tunnel.start(port, tunnel_token=cf_token, tunnel_url=cf_url)
            elif cur.get("status") == "online" and cur.get("url"):
                # Token or chat_id may have changed while tunnel stayed online -> re-sync menu button
                self._tg_bot.set_miniapp_url(str(cur["url"]))
                self._sync_menu_button_async(token, chat_id, str(cur["url"]))
        else:
            self._tg_bot.set_miniapp_url("")
            self._tunnel.stop(emit_if_already_stopped=False)
            self._webapp_server.stop()
            if reset_menu_if_disabled:
                reset_tok = token or str(prev_token or "").strip()
                reset_cid = chat_id or str(prev_chat_id or "").strip()
                if reset_tok and reset_cid:
                    self._sync_menu_button_async(reset_tok, reset_cid, None)
        self._emit("miniapp_status", self.get_miniapp_status(), target="all")

    def get_miniapp_status(self) -> dict[str, Any]:
        st = self._tunnel.get_state()
        st["local_port"] = self._webapp_server.port
        return st

    def restart_miniapp_tunnel(self) -> dict[str, Any]:
        self._tg_bot.set_miniapp_url("")
        with self._state_lock:
            self._last_menu_signature = ("", "", "")
        self._tunnel.stop(emit_if_already_stopped=False)
        self._configure_miniapp()
        return {"ok": True, "status": self.get_miniapp_status()}

    def get_telegram_bot_status(self) -> dict[str, Any]:
        return self._tg_bot.get_state()

    def send_latest_preview_to_telegram(
        self, *, notify_chat_on_error: bool = False
    ) -> dict[str, Any]:
        return self._tg_bot.send_latest_preview(notify_chat_on_error=notify_chat_on_error)

    # ------------------------------------------------------------------
    # Snapshots, Initial State & Settings
    # ------------------------------------------------------------------
    def get_settings_snapshot(self) -> dict[str, Any]:
        with self._state_lock:
            return dict(self._settings)

    def get_settings_initial_state(self) -> dict[str, Any]:
        with self._state_lock:
            self._settings["autostart_windows"] = is_autostart_enabled()
            settings_snap = dict(self._settings)
        return {
            "settings": settings_snap,
            "stats": self._transcriber.compute_history_stats(),
            "themes": self._appearance.get_themes(),
            "fonts": self._appearance.get_fonts(),
            "blender_installations": self._render.get_blender_installs(force=False),
            "telegram_bot_status": self._tg_bot.get_state(),
            "miniapp_status": self.get_miniapp_status(),
            "devices": self._transcriber.list_devices(),
            "models": AVAILABLE_MODELS,
            "hardware": self._transcriber.get_hardware_cached(),
            "paths": {
                "themes": str(THEMES_DIR),
                "fonts": str(FONTS_DIR),
                "output_base_dir": str(settings_snap.get("output_base_dir", "")),
                "save_dir": str(settings_snap.get("save_dir", "")),
            },
        }

    def get_initial_state(self) -> dict[str, Any]:
        with self._state_lock:
            self._settings["autostart_windows"] = is_autostart_enabled()
            settings_snap = dict(self._settings)
        return {
            "settings": settings_snap,
            "projects": self._render.get_projects_snapshot(),
            "history": self._transcriber.compact_history_list(),
            "stats": self._transcriber.compute_history_stats(),
            "themes": self._appearance.get_themes(),
            "fonts": self._appearance.get_fonts(),
            "blender_installations": self._render.get_blender_installs(force=False),
            "render_status": self._render.get_render_status(),
            "shutdown_scheduled": self._render.is_shutdown_scheduled(),
            "shutdown_kind": self._render.get_scheduled_power_kind(),
            "telegram_bot_status": self._tg_bot.get_state(),
            "miniapp_status": self.get_miniapp_status(),
            "hardware": self._transcriber.get_hardware_cached(),
            "viewer_server": self._viewer.get_server_info(),
            "bg_model_status": self._converter.get_bg_model_status(),
            "upscaler_models": self._upscaler.get_models_status(),
            "paths": {
                "themes": str(THEMES_DIR),
                "fonts": str(FONTS_DIR),
                "output_base_dir": str(settings_snap.get("output_base_dir", "")),
                "save_dir": str(settings_snap.get("save_dir", "")),
            },
        }

    def update_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(patch, dict):
            return self.get_settings_snapshot()

        patch_clean = sanitize_settings_patch(patch)
        if not patch_clean:
            return self.get_settings_snapshot()

        # Keep mic device name in sync so USB index shifts remain resilient
        if "mic_device" in patch_clean and "mic_device_name" not in patch_clean:
            mic_id = patch_clean["mic_device"]
            if mic_id is None:
                patch_clean["mic_device_name"] = ""
            else:
                for dev in self._transcriber.list_devices():
                    if dev["id"] == mic_id:
                        patch_clean["mic_device_name"] = dev["name"]
                        break

        cur_snap = self.get_settings_snapshot()
        prev_tg_token = str(cur_snap.get("telegram_bot_token") or "").strip()
        prev_tg_chat = str(cur_snap.get("telegram_chat_id") or "").strip()
        if "autostart_windows" in patch_clean or "start_minimized_to_tray" in patch_clean:
            want_auto = bool(
                patch_clean.get("autostart_windows", cur_snap.get("autostart_windows", False))
            )
            want_min = bool(
                patch_clean.get(
                    "start_minimized_to_tray", cur_snap.get("start_minimized_to_tray", True)
                )
            )
            if "autostart_windows" in patch_clean or want_auto:
                reg_res = set_autostart(want_auto, minimized=want_min)
                if reg_res.get("ok"):
                    patch_clean["autostart_windows"] = bool(reg_res.get("enabled", want_auto))
                else:
                    patch_clean["autostart_windows"] = is_autostart_enabled()

        with self._state_lock:
            self._settings = save_settings({**self._settings, **patch_clean})
            snapshot = dict(self._settings)

        hk_keys = {"hotkey_enabled", "hotkey_combo", "dictation_enabled", "dictation_hotkey"}
        if hk_keys.intersection(patch_clean.keys()):
            snapshot = self._apply_hotkeys_from_settings(
                snapshot, patch_keys=set(patch_clean.keys()), emit_errors=True
            )

        tg_keys = {
            "telegram_enabled",
            "telegram_remote_enabled",
            "telegram_miniapp_enabled",
            "telegram_bot_token",
            "telegram_chat_id",
            "cloudflare_tunnel_token",
            "cloudflare_tunnel_url",
        }
        if tg_keys.intersection(patch_clean.keys()):
            cf_changed = bool(
                {"cloudflare_tunnel_token", "cloudflare_tunnel_url"}.intersection(patch_clean.keys())
            )
            self._configure_telegram_bot(notify_startup=False)
            self._configure_miniapp(
                reset_menu_if_disabled=True,
                prev_token=prev_tg_token,
                prev_chat_id=prev_tg_chat,
                force_restart_tunnel=cf_changed,
            )
            self._emit("telegram_bot_status", self._tg_bot.get_state(), target="all")

        self._emit("settings_updated", {"settings": snapshot}, target="all")
        return snapshot

    def reset_settings(self, scope: str = "all") -> dict[str, Any]:
        if scope == "appearance":
            return self.update_settings(
                {
                    "theme": DEFAULT_SETTINGS["theme"],
                    "accent_color": DEFAULT_SETTINGS["accent_color"],
                    "accent_shade": DEFAULT_SETTINGS["accent_shade"],
                    "ui_scale": DEFAULT_SETTINGS["ui_scale"],
                    "transcript_font_size": DEFAULT_SETTINGS["transcript_font_size"],
                    "transcript_line_height": DEFAULT_SETTINGS["transcript_line_height"],
                    "ui_font": DEFAULT_SETTINGS["ui_font"],
                    "transcript_font": DEFAULT_SETTINGS["transcript_font"],
                }
            )
        if scope != "all":
            return self.get_settings_snapshot()

        cur_snap = self.get_settings_snapshot()
        prev_tg_token = str(cur_snap.get("telegram_bot_token") or "").strip()
        prev_tg_chat = str(cur_snap.get("telegram_chat_id") or "").strip()
        preserved_blender = str(cur_snap.get("blender_path") or "")
        preserved_blender_custom = bool(cur_snap.get("blender_path_custom", False))
        preserved_tool = cur_snap.get("active_tool", "render")
        fallback_installs: list[dict[str, str]] = []
        if not (preserved_blender and Path(preserved_blender).is_file()):
            fallback_installs = self._render.get_blender_installs(force=False)

        with self._state_lock:
            fresh = dict(DEFAULT_SETTINGS)
            fresh["active_tool"] = preserved_tool
            if preserved_blender and Path(preserved_blender).is_file():
                fresh["blender_path"] = preserved_blender
                fresh["blender_path_custom"] = preserved_blender_custom
            elif fallback_installs:
                fresh["blender_path"] = fallback_installs[0]["path"]
                fresh["blender_path_custom"] = False
            self._settings = save_settings(fresh)
            snapshot = dict(self._settings)

        set_autostart(False)
        snapshot = self._apply_hotkeys_from_settings(snapshot, emit_errors=False)
        self._configure_telegram_bot(notify_startup=False)
        self._configure_miniapp(
            reset_menu_if_disabled=True,
            prev_token=prev_tg_token,
            prev_chat_id=prev_tg_chat,
        )
        self._emit("telegram_bot_status", self._tg_bot.get_state(), target="all")
        self._emit("settings_updated", {"settings": snapshot}, target="all")
        return snapshot

    def reset_window_size(self) -> dict[str, Any]:
        layout_defaults = {
            "sidebar_width": DEFAULT_SETTINGS["sidebar_width"],
            "sidebar_collapsed": DEFAULT_SETTINGS["sidebar_collapsed"],
            "settings_nav_width": DEFAULT_SETTINGS["settings_nav_width"],
            "conv_split_ratio": DEFAULT_SETTINGS["conv_split_ratio"],
            "render_log_height": DEFAULT_SETTINGS["render_log_height"],
            "up_preview_height": DEFAULT_SETTINGS["up_preview_height"],
            "up_models_height": DEFAULT_SETTINGS["up_models_height"],
        }
        self.update_settings(layout_defaults)
        if self._window is None:
            return {"ok": False}
        try:
            self._window.resize(1240, 820)
            return {"ok": True}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def open_folder(self, target_or_key: str) -> dict[str, Any]:
        return self._appearance.open_folder(target_or_key, self.get_settings_snapshot())

    # ------------------------------------------------------------------
    # Themes & Custom Fonts
    # ------------------------------------------------------------------
    def get_themes(self) -> list[dict[str, Any]]:
        return self._appearance.get_themes()

    def reload_themes(self) -> list[dict[str, Any]]:
        themes = self._appearance.get_themes()
        self._emit("themes_updated", {"themes": themes}, target="all")
        return themes

    def import_theme(self) -> dict[str, Any]:
        owner = self._dialog_owner()
        if owner is None:
            return {"ok": False}
        result = owner.create_file_dialog(
            get_file_dialog_type("OPEN"),
            allow_multiple=True,
            file_types=("CSS темы (*.css)",),
        )
        if not result:
            return {"ok": False, "cancelled": True}
        res = self._appearance.import_theme_files(result)
        self._emit("themes_updated", {"themes": res["themes"]}, target="all")
        return res

    def get_fonts(self) -> list[dict[str, Any]]:
        return self._appearance.get_fonts()

    def upload_font(self) -> dict[str, Any]:
        owner = self._dialog_owner()
        if owner is None:
            return {"ok": False}
        result = owner.create_file_dialog(
            get_file_dialog_type("OPEN"),
            allow_multiple=True,
            file_types=("Шрифты (*.ttf;*.otf;*.woff2;*.woff)",),
        )
        if not result:
            return {"ok": False, "cancelled": True}
        res = self._appearance.upload_font_files(result)
        if res.get("ok"):
            self._emit("fonts_updated", {"fonts": res["fonts"]}, target="all")
        return res

    def delete_font(self, filename: str) -> dict[str, Any]:
        ok, font_id, err = self._appearance.delete_font_file(filename)
        if not ok:
            return {"ok": False, "error": err}
        with self._state_lock:
            changed = False
            if self._settings.get("ui_font") == font_id:
                self._settings["ui_font"] = "system"
                changed = True
            if self._settings.get("transcript_font") == font_id:
                self._settings["transcript_font"] = "system"
                changed = True
            if changed:
                self._settings = save_settings(self._settings)
            snapshot = dict(self._settings)
        fonts = self._appearance.get_fonts()
        self._emit("fonts_updated", {"fonts": fonts, "deleted_id": font_id}, target="all")
        if changed:
            self._emit("settings_updated", {"settings": snapshot}, target="all")
        return {"ok": True, "fonts": fonts, "settings": snapshot, "deleted_id": font_id}

    # ------------------------------------------------------------------
    # TOOL 1: RENDER QUEUE (delegates to RenderService)
    # ------------------------------------------------------------------
    def refresh_blender_installations(self) -> list[dict[str, str]]:
        installs = self._render.get_blender_installs(force=True)
        self._emit("blender_installs_updated", {"blender_installations": installs}, target="all")
        return installs

    def get_projects_snapshot(self) -> list[dict[str, Any]]:
        return self._render.get_projects_snapshot()

    def get_project_by_path(self, blend_path: str) -> dict[str, Any] | None:
        return self._render.get_project_by_path(blend_path)

    def get_active_project(self) -> dict[str, Any] | None:
        return self._render.get_active_project()

    def is_inspecting(self) -> bool:
        return self._render.is_inspecting()

    def get_last_project_load_error(self) -> str:
        return self._render.get_last_project_load_error()

    def is_shutdown_scheduled(self) -> bool:
        return self._render.is_shutdown_scheduled()

    def get_scheduled_power_kind(self) -> str:
        return self._render.get_scheduled_power_kind()

    def unload_whisper_if_idle(self) -> bool:
        return self._transcriber.unload_if_idle()

    def unload_upscaler_if_idle(self) -> bool:
        return self._upscaler.unload_if_idle()

    def clear_temp_recordings(self) -> dict[str, Any]:
        return self._transcriber.clear_temp_recordings()

    def is_converter_busy(self) -> bool:
        return self._converter.is_busy()

    def is_upscaler_busy(self) -> bool:
        return self._upscaler.is_busy()

    def schedule_pc_shutdown_action(self, delay_sec: int = 60) -> dict[str, Any]:
        return self._render.schedule_pc_shutdown_action(delay_sec)

    def put_pc_to_sleep_action(self, delay_sec: float = 1.5) -> dict[str, Any]:
        return self._render.put_pc_to_sleep_action(delay_sec)

    def cancel_pc_shutdown_action(self) -> dict[str, Any]:
        return self._render.cancel_pc_shutdown_action()

    def cancel_pc_shutdown(self) -> dict[str, Any]:
        return self._render.cancel_pc_shutdown_action()

    def pick_blender_exe(self) -> dict[str, Any]:
        owner = self._dialog_owner()
        if owner is None:
            return {"ok": False}
        result = owner.create_file_dialog(
            get_file_dialog_type("OPEN"),
            allow_multiple=False,
            file_types=("Blender (blender.exe)", "Все файлы (*.*)"),
        )
        if not result:
            return {"ok": False, "cancelled": True}
        chosen = result[0] if isinstance(result, (list, tuple)) else str(result)
        snapshot = self.update_settings({"blender_path": chosen, "blender_path_custom": True})
        return {"ok": True, "blender_path": chosen, "settings": snapshot}

    def pick_output_base_dir(self) -> dict[str, Any]:
        owner = self._dialog_owner()
        if owner is None:
            return {"ok": False}
        cur_out = str(self.get_settings_snapshot().get("output_base_dir") or DEFAULT_OUTPUT_DIR)
        result = owner.create_file_dialog(
            get_file_dialog_type("FOLDER"),
            directory=cur_out if Path(cur_out).exists() else str(DEFAULT_OUTPUT_DIR),
        )
        if not result:
            return {"ok": False, "cancelled": True}
        chosen = result[0] if isinstance(result, (list, tuple)) else str(result)
        try:
            Path(chosen).mkdir(parents=True, exist_ok=True)
            is_default = Path(chosen).resolve() == DEFAULT_OUTPUT_DIR.resolve()
        except OSError as exc:
            return {"ok": False, "error": f"Нет доступа к папке: {exc}"}
        snapshot = self.update_settings(
            {"output_base_dir": chosen, "output_base_dir_custom": not is_default}
        )
        return {"ok": True, "output_base_dir": chosen, "settings": snapshot}

    def reset_output_base_dir(self) -> dict[str, Any]:
        try:
            DEFAULT_OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            return {"ok": False, "error": f"Не удалось создать папку: {exc}"}
        default_str = str(DEFAULT_OUTPUT_DIR)
        snapshot = self.update_settings(
            {"output_base_dir": default_str, "output_base_dir_custom": False}
        )
        return {"ok": True, "output_base_dir": default_str, "settings": snapshot}

    def pick_scene_output_dir(self, current_dir: str = "") -> dict[str, Any]:
        owner = self._window or self._settings_window
        if owner is None:
            return {"ok": False}
        cur_out = str(self.get_settings_snapshot().get("output_base_dir") or DEFAULT_OUTPUT_DIR)
        start_dir = (
            current_dir
            if current_dir and Path(current_dir).exists()
            else (cur_out if Path(cur_out).exists() else str(DEFAULT_OUTPUT_DIR))
        )
        result = owner.create_file_dialog(get_file_dialog_type("FOLDER"), directory=start_dir)
        if not result:
            return {"ok": False, "cancelled": True}
        chosen = result[0] if isinstance(result, (list, tuple)) else str(result)
        try:
            Path(chosen).mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            return {"ok": False, "error": f"Нет доступа к папке: {exc}"}
        return {"ok": True, "path": chosen}

    def pick_blend_file(self) -> dict[str, Any]:
        if self._render.get_render_status().get("running"):
            return {"ok": False, "error": "Сначала останови текущий рендер"}
        owner = self._window or self._settings_window
        if owner is None:
            return {"ok": False}
        result = owner.create_file_dialog(
            get_file_dialog_type("OPEN"),
            allow_multiple=False,
            file_types=("Проекты Blender (*.blend)",),
        )
        if not result:
            return {"ok": False, "cancelled": True}
        chosen = result[0] if isinstance(result, (list, tuple)) else str(result)
        return self._render.load_blend_project(chosen)

    def load_blend_project(self, blend_path: str) -> dict[str, Any]:
        return self._render.load_blend_project(blend_path)

    def save_project_scenes(
        self, blend_path: str, scenes: list[dict[str, Any]], *, notify_ui: bool = False
    ) -> dict[str, Any]:
        return self._render.save_project_scenes(blend_path, scenes, notify_ui=notify_ui)

    def delete_recent_project(self, blend_path: str) -> dict[str, Any]:
        return self._render.delete_recent_project(blend_path)

    def apply_base_folder_to_scenes(
        self, blend_path: str, scenes: list[dict[str, Any]]
    ) -> dict[str, Any]:
        return self._render.apply_base_folder_to_scenes(blend_path, scenes)

    def start_active_render_remote(self) -> dict[str, Any]:
        return self._render.start_active_render_remote()

    def start_render(
        self,
        blend_path: str,
        scenes: list[dict[str, Any]],
        render_overrides: dict[str, Any],
    ) -> dict[str, Any]:
        return self._render.start_render(blend_path, scenes, render_overrides)

    def toggle_pause(self) -> dict[str, Any]:
        return self._render.toggle_pause()

    def stop_render(self) -> dict[str, Any]:
        return self._render.stop_render()

    def get_render_status(self) -> dict[str, Any]:
        return self._render.get_render_status()

    def check_scene_frames(
        self,
        output_dir: str,
        frame_start: int,
        frame_end: int,
        frame_step: int = 1,
        scene_name: str = "",
    ) -> dict[str, Any]:
        return self._render.check_scene_frames(
            output_dir=output_dir,
            frame_start=frame_start,
            frame_end=frame_end,
            frame_step=frame_step,
            scene_name=scene_name,
        )

    def render_specific_frames(
        self,
        blend_path: str,
        scene_data: dict[str, Any],
        frames_list: list[int],
        render_overrides: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return self._render.render_specific_frames(
            blend_path=blend_path,
            scene_data=scene_data,
            frames_list=frames_list,
            render_overrides=render_overrides,
        )

    def pick_telegram_projects_dir(self) -> dict[str, Any]:
        owner = self._dialog_owner()
        if owner is None:
            return {"ok": False}
        cur = str(self.get_settings_snapshot().get("telegram_projects_dir") or "").strip()
        start_dir = cur if cur and Path(cur).is_dir() else str(Path.home())
        result = owner.create_file_dialog(get_file_dialog_type("FOLDER"), directory=start_dir)
        if not result:
            return {"ok": False, "cancelled": True}
        chosen = result[0] if isinstance(result, (list, tuple)) else str(result)
        snapshot = self.update_settings({"telegram_projects_dir": chosen})
        return {"ok": True, "path": chosen, "settings": snapshot}

    def clear_telegram_projects_dir(self) -> dict[str, Any]:
        snapshot = self.update_settings({"telegram_projects_dir": ""})
        return {"ok": True, "settings": snapshot}

    def telegram_detect_chat_id(self, token: str) -> dict[str, Any]:
        # Interrupt active polling immediately so Telegram does not return 409 Conflict
        self._tg_bot.stop()
        res = detect_telegram_chat_id(token)
        if res.get("ok") and res.get("chat_id"):
            self.update_settings(
                {
                    "telegram_bot_token": token.strip(),
                    "telegram_chat_id": res["chat_id"],
                }
            )
        else:
            self._configure_telegram_bot(notify_startup=False)
            self._emit("telegram_bot_status", self._tg_bot.get_state(), target="all")
        return res

    def telegram_send_test(self, token: str, chat_id: str) -> dict[str, Any]:
        return send_telegram_message(
            token,
            chat_id,
            "MultiTool: связь с Telegram настроена. Жми кнопку «Пульт» в меню чата или кнопку ниже.",
            reply_markup=self._tg_bot.build_test_keyboard(),
        )

    # ------------------------------------------------------------------
    # TOOL 2: VOICE TRANSCRIBER (delegates to TranscriberService)
    # ------------------------------------------------------------------
    def list_devices(self) -> list[dict[str, Any]]:
        return self._transcriber.list_devices()

    def apply_replacements_to_open_text(self) -> dict[str, Any]:
        self._emit("apply_replacements_now", {}, target="main")
        return {"ok": True}

    def apply_replacements_to_item(
        self, item_id: str, text_override: str | None = None
    ) -> dict[str, Any]:
        return self._transcriber.apply_replacements_to_item(item_id, text_override=text_override)

    def pick_save_dir(self) -> dict[str, Any]:
        owner = self._dialog_owner()
        if owner is None:
            return {"ok": False}
        cur_dir = str(self.get_settings_snapshot().get("save_dir") or DEFAULT_TRANSCRIPTS_DIR)
        result = owner.create_file_dialog(
            get_file_dialog_type("FOLDER"),
            directory=cur_dir if Path(cur_dir).exists() else str(DEFAULT_TRANSCRIPTS_DIR),
        )
        if not result:
            return {"ok": False, "cancelled": True}
        chosen = result[0] if isinstance(result, (list, tuple)) else str(result)
        chosen_path = Path(chosen)
        try:
            chosen_path.mkdir(parents=True, exist_ok=True)
            is_default = chosen_path.resolve() == DEFAULT_TRANSCRIPTS_DIR.resolve()
        except OSError as exc:
            return {"ok": False, "error": f"Нет доступа к папке: {exc}"}
        snapshot = self.update_settings(
            {"save_dir": chosen, "save_dir_custom": not is_default}
        )
        return {"ok": True, "save_dir": chosen, "settings": snapshot}

    def reset_save_dir(self) -> dict[str, Any]:
        try:
            DEFAULT_TRANSCRIPTS_DIR.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            return {"ok": False, "error": f"Не удалось создать папку: {exc}"}
        default_str = str(DEFAULT_TRANSCRIPTS_DIR)
        snapshot = self.update_settings(
            {"save_dir": default_str, "save_dir_custom": False}
        )
        return {"ok": True, "save_dir": default_str, "settings": snapshot}

    def start_recording(self, append_to_id: str | None = None) -> dict[str, Any]:
        return self._transcriber.start_recording(append_to_id)

    def pause_recording(self) -> dict[str, Any]:
        return self._transcriber.pause_recording()

    def cancel_recording(self) -> dict[str, Any]:
        return self._transcriber.cancel_recording()

    def get_recording_status(self) -> dict[str, Any]:
        return self._transcriber.get_recording_status()

    def stop_recording_and_transcribe(self, from_hotkey: bool = False) -> dict[str, Any]:
        return self._transcriber.stop_recording_and_transcribe(from_hotkey)

    def pick_media_file(self) -> dict[str, Any]:
        if self._window is None:
            return {"ok": False}
        if self._transcriber.is_busy():
            return {"ok": False, "error": "Сначала заверши текущую запись или расшифровку"}
        file_types = (
            "Аудио и видео (*.mp3;*.wav;*.ogg;*.flac;*.m4a;*.aac;*.wma;*.opus;*.mp4;*.mkv;*.mov;*.avi;*.webm)",
            "Все файлы (*.*)",
        )
        result = self._window.create_file_dialog(
            get_file_dialog_type("OPEN"),
            allow_multiple=False,
            file_types=file_types,
        )
        if not result:
            return {"ok": False, "cancelled": True}
        chosen = result[0] if isinstance(result, (list, tuple)) else str(result)
        return self._transcriber.transcribe_file_path(chosen)

    def transcribe_file_path(self, file_path: str) -> dict[str, Any]:
        return self._transcriber.transcribe_file_path(file_path)

    def cancel_transcription(self) -> dict[str, Any]:
        return self._transcriber.cancel_transcription()

    def get_history_item(self, item_id: str) -> dict[str, Any]:
        return self._transcriber.get_history_item(item_id)

    def update_transcript(
        self, item_id: str, text: str | None = None, title: str | None = None
    ) -> dict[str, Any]:
        return self._transcriber.update_transcript(item_id, text, title)

    def rename_speaker(
        self, item_id: str, speaker_id: str, new_name: str
    ) -> dict[str, Any]:
        return self._transcriber.rename_speaker(item_id, speaker_id, new_name)

    def delete_history_item(self, item_id: str) -> dict[str, Any]:
        return self._transcriber.delete_history_item(item_id)

    def save_to_default_folder(
        self,
        item_id: str,
        fmt: str = "txt",
        include_timestamps: bool | None = None,
    ) -> dict[str, Any]:
        return self._transcriber.save_to_default_folder(item_id, fmt, include_timestamps)

    def export_transcript(
        self,
        item_id: str,
        fmt: str = "txt",
        include_timestamps: bool | None = None,
    ) -> dict[str, Any]:
        if self._window is None:
            return {"ok": False}
        res_item = self._transcriber.get_history_item(item_id)
        if not res_item.get("ok"):
            return res_item
        item = res_item["item"]
        cur_s = self.get_settings_snapshot()
        save_dir_str = str(cur_s.get("save_dir") or DEFAULT_TRANSCRIPTS_DIR)
        default_ts = bool(cur_s.get("save_timestamps", False))

        fmt_clean = fmt.lower().lstrip(".")
        use_ts = default_ts if include_timestamps is None else bool(include_timestamps)
        default_name = f"{sanitize_filename(item.get('title') or 'transcript')}.{fmt_clean}"
        filter_label = {
            "txt": "Текстовый файл (*.txt)",
            "srt": "Субтитры SRT (*.srt)",
            "md": "Markdown (*.md)",
        }.get(fmt_clean, "Все файлы (*.*)")

        result = self._window.create_file_dialog(
            get_file_dialog_type("SAVE"),
            directory=save_dir_str if Path(save_dir_str).exists() else str(DEFAULT_TRANSCRIPTS_DIR),
            save_filename=default_name,
            file_types=(filter_label,),
        )
        if not result:
            return {"ok": False, "cancelled": True}

        out_str = result[0] if isinstance(result, (list, tuple)) else str(result)
        out_path = Path(out_str)
        if not out_path.suffix:
            out_path = out_path.with_suffix(f".{fmt_clean}")
        return self._transcriber.export_transcript_to_path(item_id, out_path, fmt_clean, use_ts)

    def copy_to_clipboard(self, text: str) -> dict[str, Any]:
        ok = copy_text_to_clipboard(text)
        if ok:
            return {"ok": True}
        return {"ok": False, "error": "Не удалось скопировать в буфер обмена"}

    # ------------------------------------------------------------------
    # TOOL 3: VIEWER / LOOKDEV (A/B Comparison & Flipbook)
    # ------------------------------------------------------------------
    def get_viewer_server_info(self) -> dict[str, Any]:
        return self._viewer.get_server_info()

    def viewer_inspect_image(self, file_path: str) -> dict[str, Any]:
        return self._viewer.inspect_image(file_path)

    def viewer_pick_image(self, slot: str = "A", allow_multiple: bool = False) -> dict[str, Any]:
        owner = self._window or self._settings_window
        if owner is None:
            return {"ok": False}
        result = owner.create_file_dialog(
            get_file_dialog_type("OPEN"),
            allow_multiple=bool(allow_multiple),
            file_types=(
                "Изображения (*.png;*.jpg;*.jpeg;*.webp;*.avif;*.bmp;*.tif;*.tiff;*.exr;*.hdr;*.tga;*.dds;*.psd;*.qoi;*.gif;*.ico)",
                "Все файлы (*.*)",
            ),
        )
        if not result:
            return {"ok": False, "cancelled": True}
        chosen_list = list(result) if isinstance(result, (list, tuple)) else [str(result)]
        if allow_multiple and len(chosen_list) >= 2:
            items: list[dict[str, Any]] = []
            for p in chosen_list[:2]:
                info = self._viewer.inspect_image(str(p))
                if info.get("ok"):
                    items.append(info)
            if not items:
                return {"ok": False, "error": "Не удалось открыть выбранные изображения"}
            return {"ok": True, "multiple": True, "items": items, "slot": str(slot or "A").upper()}
        res = self._viewer.inspect_image(str(chosen_list[0]))
        if res.get("ok"):
            res["slot"] = str(slot or "A").upper()
        return res

    def viewer_load_sequence(self, path_or_dir: str) -> dict[str, Any]:
        return self._viewer.load_sequence(path_or_dir)

    def viewer_pick_sequence_folder(self) -> dict[str, Any]:
        owner = self._window or self._settings_window
        if owner is None:
            return {"ok": False}
        cur_out = str(self.get_settings_snapshot().get("output_base_dir") or DEFAULT_OUTPUT_DIR)
        result = owner.create_file_dialog(
            get_file_dialog_type("FOLDER"),
            directory=cur_out if Path(cur_out).exists() else str(DEFAULT_OUTPUT_DIR),
        )
        if not result:
            return {"ok": False, "cancelled": True}
        chosen = result[0] if isinstance(result, (list, tuple)) else str(result)
        return self._viewer.load_sequence(chosen)

    def viewer_pick_sequence_file(self) -> dict[str, Any]:
        owner = self._window or self._settings_window
        if owner is None:
            return {"ok": False}
        cur_out = str(self.get_settings_snapshot().get("output_base_dir") or DEFAULT_OUTPUT_DIR)
        result = owner.create_file_dialog(
            get_file_dialog_type("OPEN"),
            directory=cur_out if Path(cur_out).exists() else str(DEFAULT_OUTPUT_DIR),
            allow_multiple=False,
            file_types=(
                "Кадры секвенции (*.png;*.jpg;*.jpeg;*.exr;*.tif;*.tiff;*.webp)",
                "Все файлы (*.*)",
            ),
        )
        if not result:
            return {"ok": False, "cancelled": True}
        chosen = result[0] if isinstance(result, (list, tuple)) else str(result)
        return self._viewer.load_sequence(chosen)

    # ------------------------------------------------------------------
    # TOOL 4: CONVERTER & BATCH PROCESSING
    # ------------------------------------------------------------------
    def converter_get_bg_model_status(self) -> dict[str, Any]:
        return self._converter.get_bg_model_status()

    def converter_download_bg_model(self) -> dict[str, Any]:
        return self._converter.download_bg_model()

    def converter_cancel_bg_model_download(self) -> dict[str, Any]:
        return self._converter.cancel_bg_model_download()

    def converter_pick_images(self) -> dict[str, Any]:
        owner = self._window or self._settings_window
        if owner is None:
            return {"ok": False}
        result = owner.create_file_dialog(
            get_file_dialog_type("OPEN"),
            allow_multiple=True,
            file_types=(
                "Изображения (*.png;*.jpg;*.jpeg;*.webp;*.avif;*.bmp;*.tif;*.tiff;*.exr;*.hdr;*.tga;*.dds;*.psd;*.qoi;*.gif;*.ico;*.jp2)",
                "Все файлы (*.*)",
            ),
        )
        if not result:
            return {"ok": False, "cancelled": True}
        paths = list(result) if isinstance(result, (list, tuple)) else [str(result)]
        return self._converter.inspect_images(paths)

    def converter_inspect_images(self, paths: list[str]) -> dict[str, Any]:
        return self._converter.inspect_images(paths)

    def converter_extract_palette(self, image_path: str, color_count: int = 6) -> dict[str, Any]:
        return self._converter.extract_palette(image_path, color_count=color_count)

    def converter_pick_output_dir(self, current_dir: str = "") -> dict[str, Any]:
        owner = self._window or self._settings_window
        if owner is None:
            return {"ok": False}
        cur_out = str(self.get_settings_snapshot().get("output_base_dir") or DEFAULT_OUTPUT_DIR)
        start_dir = (
            current_dir
            if current_dir and Path(current_dir).exists()
            else (cur_out if Path(cur_out).exists() else str(DEFAULT_OUTPUT_DIR))
        )
        result = owner.create_file_dialog(get_file_dialog_type("FOLDER"), directory=start_dir)
        if not result:
            return {"ok": False, "cancelled": True}
        chosen = result[0] if isinstance(result, (list, tuple)) else str(result)
        try:
            Path(chosen).mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            return {"ok": False, "error": f"Нет доступа к папке: {exc}"}
        return {"ok": True, "path": chosen}

    def converter_start_image_batch(
        self, files: list[str], options: dict[str, Any]
    ) -> dict[str, Any]:
        return self._converter.start_image_batch(files, options)

    def converter_cancel_image_batch(self) -> dict[str, Any]:
        return self._converter.cancel_image_batch()

    def converter_pick_sequence_folder(self) -> dict[str, Any]:
        owner = self._window or self._settings_window
        if owner is None:
            return {"ok": False}
        cur_out = str(self.get_settings_snapshot().get("output_base_dir") or DEFAULT_OUTPUT_DIR)
        result = owner.create_file_dialog(
            get_file_dialog_type("FOLDER"),
            directory=cur_out if Path(cur_out).exists() else str(DEFAULT_OUTPUT_DIR),
        )
        if not result:
            return {"ok": False, "cancelled": True}
        chosen = result[0] if isinstance(result, (list, tuple)) else str(result)
        return self._converter.inspect_video_source(chosen)

    def converter_pick_video_file(self) -> dict[str, Any]:
        owner = self._window or self._settings_window
        if owner is None:
            return {"ok": False}
        result = owner.create_file_dialog(
            get_file_dialog_type("OPEN"),
            allow_multiple=False,
            file_types=(
                "Видеофайлы (*.mp4;*.m4v;*.mov;*.mkv;*.avi;*.webm;*.flv;*.wmv;*.ts;*.mts;*.mpg;*.mpeg;*.3gp)",
                "Все файлы (*.*)",
            ),
        )
        if not result:
            return {"ok": False, "cancelled": True}
        chosen = result[0] if isinstance(result, (list, tuple)) else str(result)
        return self._converter.inspect_video_source(chosen)

    def converter_inspect_video_source(self, path_or_dir: str) -> dict[str, Any]:
        return self._converter.inspect_video_source(path_or_dir)

    def converter_start_video_job(self, options: dict[str, Any]) -> dict[str, Any]:
        return self._converter.start_video_job(options)

    def converter_cancel_video_job(self) -> dict[str, Any]:
        return self._converter.cancel_video_job()

    def converter_pick_audio_files(self) -> dict[str, Any]:
        owner = self._window or self._settings_window
        if owner is None:
            return {"ok": False}
        result = owner.create_file_dialog(
            get_file_dialog_type("OPEN"),
            allow_multiple=True,
            file_types=(
                "Аудио и видео с аудио (*.mp3;*.wav;*.flac;*.m4a;*.aac;*.ogg;*.opus;*.wma;*.aiff;*.aif;*.ac3;*.amr;*.mp4;*.mkv;*.mov;*.webm)",
                "Все файлы (*.*)",
            ),
        )
        if not result:
            return {"ok": False, "cancelled": True}
        paths = list(result) if isinstance(result, (list, tuple)) else [str(result)]
        return self._converter.inspect_audio_files(paths)

    def converter_inspect_audio_files(self, paths: list[str]) -> dict[str, Any]:
        return self._converter.inspect_audio_files(paths)

    def converter_start_audio_batch(
        self, files: list[str], options: dict[str, Any]
    ) -> dict[str, Any]:
        return self._converter.start_audio_batch(files, options)

    def converter_cancel_audio_batch(self) -> dict[str, Any]:
        return self._converter.cancel_audio_batch()

    # ------------------------------------------------------------------
    # TOOL 5: LOCAL AI UPSCALER (F-03)
    # ------------------------------------------------------------------
    def upscaler_get_models_status(self) -> dict[str, Any]:
        return self._upscaler.get_models_status()

    def upscaler_download_model(self, model_id: str) -> dict[str, Any]:
        return self._upscaler.download_model(model_id)

    def upscaler_cancel_model_download(self, model_id: str) -> dict[str, Any]:
        return self._upscaler.cancel_model_download(model_id)

    def upscaler_delete_model(self, model_id: str) -> dict[str, Any]:
        return self._upscaler.delete_model(model_id)

    def upscaler_pick_images(self) -> dict[str, Any]:
        owner = self._window or self._settings_window
        if owner is None:
            return {"ok": False}
        result = owner.create_file_dialog(
            get_file_dialog_type("OPEN"),
            allow_multiple=True,
            file_types=(
                "Изображения (*.png;*.jpg;*.jpeg;*.webp;*.avif;*.bmp;*.tif;*.tiff;*.exr;*.hdr;*.tga;*.dds;*.psd;*.qoi;*.gif)",
                "Все файлы (*.*)",
            ),
        )
        if not result:
            return {"ok": False, "cancelled": True}
        paths = list(result) if isinstance(result, (list, tuple)) else [str(result)]
        return self._upscaler.inspect_images(paths)

    def upscaler_pick_folder(self) -> dict[str, Any]:
        owner = self._window or self._settings_window
        if owner is None:
            return {"ok": False}
        cur_out = str(self.get_settings_snapshot().get("output_base_dir") or DEFAULT_OUTPUT_DIR)
        result = owner.create_file_dialog(
            get_file_dialog_type("FOLDER"),
            directory=cur_out if Path(cur_out).exists() else str(DEFAULT_OUTPUT_DIR),
        )
        if not result:
            return {"ok": False, "cancelled": True}
        chosen = result[0] if isinstance(result, (list, tuple)) else str(result)
        return self._upscaler.inspect_folder(chosen)

    def upscaler_inspect_images(self, paths: list[str]) -> dict[str, Any]:
        clean = [str(p).strip() for p in (paths or []) if str(p).strip()]
        if len(clean) == 1 and Path(clean[0]).is_dir():
            return self._upscaler.inspect_folder(clean[0])
        return self._upscaler.inspect_images(clean)

    def upscaler_pick_output_dir(self, current_dir: str = "") -> dict[str, Any]:
        return self.converter_pick_output_dir(current_dir)

    def upscaler_start_batch(
        self, files: list[str], options: dict[str, Any]
    ) -> dict[str, Any]:
        return self._upscaler.start_batch(files, options)

    def upscaler_cancel_batch(self) -> dict[str, Any]:
        return self._upscaler.cancel_batch()

    def upscaler_save_result(self, staged_path: str) -> dict[str, Any]:
        info = self._upscaler.get_staged_info(staged_path)
        if not info:
            return {"ok": False, "error": "Результат для скачивания не найден"}
        owner = self._window or self._settings_window
        if owner is None:
            return {"ok": False}

        fmt = str(info.get("format") or "PNG").upper()
        ext = str(info.get("ext") or ".png").lower()
        fmt_filters = {
            "PNG": "PNG изображение (*.png)",
            "JPEG": "JPEG изображение (*.jpg;*.jpeg)",
            "WEBP": "WebP изображение (*.webp)",
            "TIFF": "TIFF изображение (*.tif;*.tiff)",
        }
        primary_filter = fmt_filters.get(fmt, f"Изображение (*{ext})")
        file_types = (
            primary_filter,
            "PNG изображение (*.png)",
            "JPEG изображение (*.jpg;*.jpeg)",
            "WebP изображение (*.webp)",
            "TIFF изображение (*.tif;*.tiff)",
            "Все файлы (*.*)",
        )
        # Deduplicate while preserving order
        seen: set[str] = set()
        unique_types = tuple(ft for ft in file_types if not (ft in seen or seen.add(ft)))

        pref_dir = str(info.get("preferred_dir") or info.get("default_dir") or DEFAULT_OUTPUT_DIR)
        init_dir = pref_dir if Path(pref_dir).is_dir() else str(DEFAULT_OUTPUT_DIR)
        result = owner.create_file_dialog(
            get_file_dialog_type("SAVE"),
            directory=init_dir,
            save_filename=str(info.get("suggested_name") or f"upscaled{ext}"),
            file_types=unique_types,
        )
        if not result:
            return {"ok": False, "cancelled": True}
        chosen = result[0] if isinstance(result, (list, tuple)) else str(result)
        return self._upscaler.save_staged_to_path(staged_path, chosen)

    def upscaler_save_all_results(self, staged_paths: list[str]) -> dict[str, Any]:
        valid = [str(p) for p in (staged_paths or []) if self._upscaler.get_staged_info(str(p))]
        if not valid:
            return {"ok": False, "error": "Нет готовых результатов для сохранения"}
        owner = self._window or self._settings_window
        if owner is None:
            return {"ok": False}
        first_info = self._upscaler.get_staged_info(valid[0]) or {}
        pref_dir = str(first_info.get("preferred_dir") or first_info.get("default_dir") or DEFAULT_OUTPUT_DIR)
        init_dir = pref_dir if Path(pref_dir).is_dir() else str(DEFAULT_OUTPUT_DIR)
        result = owner.create_file_dialog(
            get_file_dialog_type("FOLDER"),
            directory=init_dir,
        )
        if not result:
            return {"ok": False, "cancelled": True}
        chosen = result[0] if isinstance(result, (list, tuple)) else str(result)
        return self._upscaler.save_all_staged_to_dir(valid, chosen)

    def upscaler_clear_staged(self, staged_paths: list[str] | None = None) -> dict[str, Any]:
        return self._upscaler.clear_staged(staged_paths)

    # ------------------------------------------------------------------
    # Context-Aware Global Drag & Drop Router
    # ------------------------------------------------------------------
    def handle_dropped_paths(self, paths: list[str]) -> dict[str, Any]:
        clean_paths = [str(p).strip() for p in (paths or []) if str(p).strip()]
        if not clean_paths:
            return {"ok": False, "error": "Нет перетащенных файлов"}

        active_tool = str(self.get_settings_snapshot().get("active_tool") or "render")
        path_objs = [Path(p) for p in clean_paths]

        # 1. .blend always routes to Blender Render Queue
        blend_file = next((p for p in path_objs if p.is_file() and p.suffix.lower() == ".blend"), None)
        if blend_file is not None:
            res = self.load_blend_project(str(blend_file))
            if res.get("ok"):
                self._emit("switch_tool", {"tool": "render"})
            elif res.get("error"):
                self._emit("drop_error", {"error": res["error"]})
            return res

        dirs = [p for p in path_objs if p.is_dir()]
        images = [p for p in path_objs if p.is_file() and p.suffix.lower() in IMAGE_EXTENSIONS]
        videos = [p for p in path_objs if p.is_file() and p.suffix.lower() in VIDEO_EXTENSIONS]
        audios = [p for p in path_objs if p.is_file() and p.suffix.lower() in AUDIO_EXTENSIONS]
        media = [p for p in path_objs if p.is_file() and p.suffix.lower() in MEDIA_EXTENSIONS]

        # 2. Active tab is Converter -> route folders, images, videos, or audio there
        if active_tool == "converter":
            conv_svc = getattr(self, "_converter", None)
            if conv_svc is not None and conv_svc.is_busy():
                err = "Конвертер сейчас занят. Дождись окончания или отмени текущую задачу."
                self._emit("drop_error", {"error": err})
                return {"ok": False, "error": err}
            if dirs:
                self._emit("converter_files_dropped", {"kind": "folder", "paths": [str(dirs[0])]})
                return {"ok": True, "routed": "converter_folder"}
            if images:
                self._emit(
                    "converter_files_dropped",
                    {"kind": "images", "paths": [str(p) for p in images]},
                )
                return {"ok": True, "routed": "converter_images"}
            if videos:
                self._emit(
                    "converter_files_dropped",
                    {"kind": "video", "paths": [str(videos[0])]},
                )
                return {"ok": True, "routed": "converter_video"}
            if audios:
                self._emit(
                    "converter_files_dropped",
                    {"kind": "audio", "paths": [str(p) for p in audios]},
                )
                return {"ok": True, "routed": "converter_audio"}
            if media:
                res = self.transcribe_file_path(str(media[0]))
                if res.get("ok"):
                    self._emit("switch_tool", {"tool": "transcriber"})
                elif res.get("error"):
                    self._emit("drop_error", {"error": res["error"]})
                return res

        # 3. Active tab is Viewer -> route folders or images to Viewer
        if active_tool == "viewer":
            if dirs:
                self._emit("viewer_files_dropped", {"kind": "folder", "paths": [str(dirs[0])]})
                return {"ok": True, "routed": "viewer_folder"}
            if images:
                self._emit(
                    "viewer_files_dropped",
                    {"kind": "images", "paths": [str(p) for p in images]},
                )
                return {"ok": True, "routed": "viewer_images"}

        # 3.5 Active tab is Upscaler -> route folders or images to Upscaler
        if active_tool == "upscaler":
            up_svc = getattr(self, "_upscaler", None)
            if up_svc is not None and up_svc.is_busy():
                err = "Апскейлер сейчас занят. Дождись окончания или отмени текущую задачу."
                self._emit("drop_error", {"error": err})
                return {"ok": False, "error": err}
            if dirs:
                self._emit("upscaler_files_dropped", {"kind": "folder", "paths": [str(dirs[0])]})
                return {"ok": True, "routed": "upscaler_folder"}
            if images:
                self._emit(
                    "upscaler_files_dropped",
                    {"kind": "images", "paths": [str(p) for p in images]},
                )
                return {"ok": True, "routed": "upscaler_images"}

        # 4. Default auto-routing (preserves original Transcriber behavior for audio/video)
        if media:
            res = self.transcribe_file_path(str(media[0]))
            if res.get("ok"):
                self._emit("switch_tool", {"tool": "transcriber"})
            elif res.get("error"):
                self._emit("drop_error", {"error": res["error"]})
            return res

        if dirs:
            self._emit("switch_tool", {"tool": "viewer"})
            self._emit("viewer_files_dropped", {"kind": "folder", "paths": [str(dirs[0])]})
            return {"ok": True, "routed": "viewer_folder"}

        if images:
            if len(images) > 2:
                self._emit("switch_tool", {"tool": "converter"})
                self._emit(
                    "converter_files_dropped",
                    {"kind": "images", "paths": [str(p) for p in images]},
                )
                return {"ok": True, "routed": "converter_images"}
            self._emit("switch_tool", {"tool": "viewer"})
            self._emit(
                "viewer_files_dropped",
                {"kind": "images", "paths": [str(p) for p in images]},
            )
            return {"ok": True, "routed": "viewer_images"}

        first_ext = path_objs[0].suffix.lower() or "без расширения"
        err = (
            f"Неподдерживаемый формат ({first_ext}). "
            "Поддерживаются .blend, изображения, папки с секвенциями и аудио/видео файлы."
        )
        self._emit("drop_error", {"error": err})
        return {"ok": False, "error": err}
