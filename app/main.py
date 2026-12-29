from __future__ import annotations

import ctypes
import os
import sys
import threading
import traceback
from datetime import datetime

# Register NVIDIA CUDA 12 DLLs before importing ctranslate2 / faster-whisper
from app.transcriber import register_cuda_dlls

register_cuda_dlls()

import webview

from app.api import MultiToolAPI
from app.config import DATA_DIR, ensure_directories, load_settings
from app.system_utils import SingleInstanceGuard
from app.tray import TrayManager
from app.window_utils import (
    APP_DIR,
    APP_TITLE,
    BASE_DIR,
    ICON_PATH,
    apply_window_icon,
    bring_window_to_front,
    clear_taskbar_properties,
    get_theme_background_color,
    set_windows_app_id,
)

WEB_DIR = APP_DIR / "web"


def _extract_webview2_drop_paths(additional_objects: object) -> list[str]:
    """Extract filesystem paths from WebView2 CoreWebView2File AdditionalObjects."""
    if additional_objects is None:
        return []
    paths: list[str] = []
    seen: set[str] = set()
    try:
        items = list(additional_objects)  # type: ignore[arg-type]
    except Exception:
        return []
    for obj in items:
        raw_path = getattr(obj, "Path", None)
        if not raw_path:
            continue
        p_str = str(raw_path).strip()
        if p_str and p_str not in seen:
            seen.add(p_str)
            paths.append(p_str)
    return paths


def _bind_drag_and_drop(
    window: webview.Window,
    api: MultiToolAPI,
    bound_state: dict[str, object],
) -> None:
    """Bind zero-overhead native WebView2 file drop without pywebview DOM serialization.

    pywebview's `window.dom.document.events.dragover/drop` runs `domJSON.toJSON(document)`
    synchronously on every dragover tick (60-120 Hz), serializing the entire 2200-line
    DOM into multi-megabyte JSON and freezing WebView2/WinForms solid.
    Instead, JS sends `window.chrome.webview.postMessageWithAdditionalObjects('FilesDropped', files)`
    on `drop` only; pywebview ignores `'FilesDropped'` when `_dnd_state['num_listeners'] == 0`,
    while our native `WebMessageReceived` listener extracts `CoreWebView2File.Path` directly
    and dispatches `api.handle_dropped_paths(paths)` on a daemon thread.
    """
    if bound_state.get("bound"):
        return

    native = getattr(window, "native", None)
    wv = getattr(native, "webview", None) if native is not None else None
    if wv is not None and hasattr(wv, "WebMessageReceived"):
        def _on_web_message(_sender: object, args: object) -> None:
            if bound_state.get("closed"):
                return
            try:
                msg_json = args.get_WebMessageAsJson()  # type: ignore[attr-defined]
            except Exception:
                return
            if msg_json != '"FilesDropped"':
                return
            try:
                additional = args.get_AdditionalObjects()  # type: ignore[attr-defined]
            except Exception:
                return
            paths = _extract_webview2_drop_paths(additional)
            if not paths:
                return
            threading.Thread(
                target=api.handle_dropped_paths,
                args=(paths,),
                daemon=True,
                name="MultiTool-DropHandler",
            ).start()

        try:
            wv.WebMessageReceived += _on_web_message
            bound_state["bound"] = True
            bound_state["webview"] = wv
            bound_state["handler"] = _on_web_message
            return
        except Exception:
            pass

    # Non-EdgeChromium fallback: bind ONLY `drop` (never `dragover`)
    try:
        from webview.dom import DOMEventHandler

        def on_drop(e: dict) -> None:
            if bound_state.get("closed"):
                return
            files = (e.get("dataTransfer") or {}).get("files") or []
            paths = [
                str(f.get("pywebviewFullPath"))
                for f in files
                if f.get("pywebviewFullPath")
            ]
            if paths:
                api.handle_dropped_paths(paths)

        window.dom.document.events.drop += DOMEventHandler(
            on_drop, prevent_default=True, stop_propagation=False
        )
        bound_state["bound"] = True
    except Exception:
        bound_state["bound"] = False


def _unbind_drag_and_drop(bound_state: dict[str, object]) -> None:
    bound_state["closed"] = True
    wv = bound_state.get("webview")
    handler = bound_state.get("handler")
    if wv is not None and handler is not None:
        try:
            wv.WebMessageReceived -= handler
        except Exception:
            pass
    bound_state["webview"] = None
    bound_state["handler"] = None


def main() -> None:
    set_windows_app_id()
    ensure_directories()
    cli_args = {a.strip().lower() for a in sys.argv[1:]}
    launched_from_autostart = ("--autostart" in cli_args) or ("--minimized" in cli_args)
    launched_minimized = "--minimized" in cli_args

    instance_guard = SingleInstanceGuard()
    if not instance_guard.acquire():
        if not launched_minimized:
            instance_guard.notify_existing("SHOW")
        return

    # Start wake listener immediately so a second launch during startup never hits a stale port
    pending_show = threading.Event()
    window_ready = threading.Event()
    window_ref: list[webview.Window | None] = [None]
    api: MultiToolAPI | None = None
    tray: TrayManager | None = None

    def show_main_window() -> None:
        win = window_ref[0]
        if win is None or not window_ready.is_set():
            pending_show.set()
            return
        bring_window_to_front(win)

    try:
        instance_guard.start_listener(show_main_window)

        startup_settings = load_settings(detect_blender=True)
        start_hidden = launched_minimized and bool(startup_settings.get("start_minimized_to_tray", False))

        api = MultiToolAPI(
            started_minimized=start_hidden,
            started_from_autostart=launched_from_autostart,
            initial_settings=startup_settings,
        )
        api.bind_show_window_callback(show_main_window)
        index_url = (WEB_DIR / "index.html").resolve().as_uri()
        api.set_web_url(index_url)

        bg_color = get_theme_background_color(startup_settings.get("theme"))
        window = webview.create_window(
            title=APP_TITLE,
            url=index_url,
            js_api=getattr(api, "js_facade", api),
            width=1240,
            height=820,
            min_size=(640, 520),
            background_color=bg_color,
            text_select=True,
            hidden=start_hidden,
        )
        window_ref[0] = window
        api.bind_window(window)

        force_exit = threading.Event()
        tray_balloon_shown = [False]
        dnd_state: dict[str, object] = {"bound": False, "closed": False}

        def exit_application() -> None:
            force_exit.set()
            try:
                if tray is not None:
                    tray.dispose()
            except Exception:
                pass
            try:
                if api is not None:
                    api.close_settings_window()
            except Exception:
                pass
            try:
                clear_taskbar_properties(window)
            except Exception:
                pass
            try:
                window.destroy()
            except Exception:
                pass

        tray = TrayManager(
            icon_path=ICON_PATH,
            title=APP_TITLE,
            on_show=show_main_window,
            on_toggle_pause=lambda: api.toggle_pause() if api else None,
            on_stop_render=lambda: api.stop_render() if api else None,
            on_exit=exit_application,
            get_render_status=lambda: api.get_render_status() if api else {},
        )
        api.bind_tray(tray)

        def on_before_show() -> None:
            apply_window_icon(window, APP_TITLE, before_show=True)

        def on_shown() -> None:
            apply_window_icon(window, APP_TITLE)
            if tray is not None:
                tray.attach(window)

        def on_loaded() -> None:
            apply_window_icon(window, APP_TITLE)
            if tray is not None:
                tray.attach(window)
            if api is not None:
                api.mark_window_ready(window)
                _bind_drag_and_drop(window, api, dnd_state)
            window_ready.set()
            if pending_show.is_set() or (launched_from_autostart and not start_hidden):
                pending_show.clear()
                bring_window_to_front(window)

        def on_closing() -> bool | None:
            if force_exit.is_set():
                clear_taskbar_properties(window)
                return True
            if api is not None and api.should_close_to_tray():
                if tray is not None:
                    tray.attach(window)
                try:
                    api.close_settings_window()
                except Exception:
                    pass
                try:
                    window.hide()
                except Exception:
                    pass
                if not tray_balloon_shown[0] and tray is not None:
                    tray_balloon_shown[0] = True
                    active_parts: list[str] = []
                    if api.get_render_status().get("running"):
                        active_parts.append("рендер")
                    if getattr(api, "is_converter_busy", lambda: False)():
                        active_parts.append("конвертация")
                    if getattr(api, "is_upscaler_busy", lambda: False)():
                        active_parts.append("апскейл")
                    if api.get_telegram_bot_status().get("running"):
                        active_parts.append("Telegram-пульт")
                    if active_parts:
                        note = f"Свёрнуто в трей. Активно в фоне: {', '.join(active_parts)}."
                    else:
                        note = "Свёрнуто в трей. Нажми на иконку в трее, чтобы вернуть окно."
                    tray.show_balloon(APP_TITLE, note)
                return False
            clear_taskbar_properties(window)
            return True

        def on_closed() -> None:
            window_ready.clear()
            _unbind_drag_and_drop(dnd_state)
            if api is not None:
                api.mark_window_closed(window)
            if tray is not None:
                tray.dispose()
            if api is not None:
                api.shutdown()
            instance_guard.release()

        window.events.before_show += on_before_show
        window.events.shown += on_shown
        window.events.loaded += on_loaded
        window.events.closing += on_closing
        window.events.closed += on_closed

        debug_mode = os.environ.get("MULTITOOL_DEBUG", "0") == "1"
        webview_cache_dir = DATA_DIR / "webview_cache"
        webview_cache_dir.mkdir(parents=True, exist_ok=True)
        start_kwargs: dict = {
            "debug": debug_mode,
            "private_mode": False,
            "storage_path": str(webview_cache_dir),
        }
        if ICON_PATH.exists():
            start_kwargs["icon"] = str(ICON_PATH)
        webview.start(**start_kwargs)
    finally:
        window_ready.clear()
        if tray is not None:
            try:
                tray.dispose()
            except Exception:
                pass
        if api is not None:
            try:
                api.shutdown()
            except Exception:
                pass
        try:
            instance_guard.release()
        except Exception:
            pass


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        err_text = traceback.format_exc()
        try:
            log_dir = BASE_DIR / "data"
            log_dir.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            with (log_dir / "crash.log").open("a", encoding="utf-8") as fh:
                fh.write(f"\n=== MultiTool crash ({stamp}) ===\n{err_text}\n")
        except Exception:
            pass
        if os.name == "nt":
            try:
                ctypes.windll.user32.MessageBoxW(
                    None,
                    f"Ошибка запуска MultiTool:\n{exc}\n\nПодробности в data\\crash.log",
                    APP_TITLE,
                    0x10,
                )
            except Exception:
                pass
        raise
