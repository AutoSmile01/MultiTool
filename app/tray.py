from __future__ import annotations

import atexit
import os
import threading
import time
from pathlib import Path
from typing import Any, Callable


class TrayManager:
    """Native Windows system tray icon using WinForms NotifyIcon on pywebview's UI thread."""

    def __init__(
        self,
        *,
        icon_path: Path,
        title: str,
        on_show: Callable[[], None],
        on_toggle_pause: Callable[[], None],
        on_stop_render: Callable[[], None],
        on_exit: Callable[[], None],
        get_render_status: Callable[[], dict[str, Any]],
    ) -> None:
        self._icon_path = icon_path
        self._title = title
        self._on_show = on_show
        self._on_toggle_pause = on_toggle_pause
        self._on_stop_render = on_stop_render
        self._on_exit = on_exit
        self._get_render_status = get_render_status
        self._lock = threading.Lock()
        self._native: Any = None
        self._notify_icon: Any = None
        self._icon_gdi: Any = None
        self._bold_font: Any = None
        self._menu: Any = None
        self._attach_requested = False
        self._created = False
        self._disposed = False
        self._last_show_ts = 0.0
        self._pending_balloon: tuple[str, str, int] | None = None
        atexit.register(self.dispose)

    def _dispatch_ui(self, fn: Callable[[], None]) -> bool:
        native = self._native
        if native is None:
            return False
        try:
            if getattr(native, "IsDisposed", False):
                return False
            # Hidden WinForms forms before handle creation report InvokeRequired == False
            # even from background threads. Never execute WinForms UI creation off-thread.
            if not getattr(native, "IsHandleCreated", False):
                return False
            if getattr(native, "InvokeRequired", False):
                import System  # type: ignore

                native.BeginInvoke(System.Action(fn))
            else:
                fn()
            return True
        except Exception:
            return False

    @staticmethod
    def _run_async(fn: Callable[[], None]) -> None:
        threading.Thread(target=fn, daemon=True).start()

    def _trigger_show(self) -> None:
        now = time.monotonic()
        if (now - self._last_show_ts) < 0.35:
            return
        self._last_show_ts = now
        self._on_show()

    def attach(self, window: Any) -> bool:
        if os.name != "nt":
            return False
        native = getattr(window, "native", None)
        if native is None:
            return False
        with self._lock:
            if self._disposed:
                return False
            if self._created:
                return True
            self._native = native
            if self._attach_requested:
                return True
            self._attach_requested = True

        def _setup() -> None:
            with self._lock:
                if self._created or self._disposed:
                    return
            try:
                import System  # type: ignore
                import System.Drawing  # type: ignore
                import System.Windows.Forms as WinForms  # type: ignore

                menu = WinForms.ContextMenuStrip()

                item_open = WinForms.ToolStripMenuItem("Открыть MultiTool")
                bold_font = None
                try:
                    bold_font = System.Drawing.Font(
                        item_open.Font, System.Drawing.FontStyle.Bold
                    )
                    item_open.Font = bold_font
                except Exception:
                    bold_font = None
                item_open.Click += lambda _s, _e: self._trigger_show()

                sep1 = WinForms.ToolStripSeparator()

                item_pause = WinForms.ToolStripMenuItem("Пауза рендера")
                item_pause.Enabled = False
                item_pause.Click += lambda _s, _e: self._run_async(self._on_toggle_pause)

                item_stop = WinForms.ToolStripMenuItem("Остановить рендер")
                item_stop.Enabled = False
                item_stop.Click += lambda _s, _e: self._run_async(self._on_stop_render)

                sep2 = WinForms.ToolStripSeparator()

                item_exit = WinForms.ToolStripMenuItem("Выход")
                item_exit.Click += lambda _s, _e: self._run_async(self._on_exit)

                menu.Items.Add(item_open)
                menu.Items.Add(sep1)
                menu.Items.Add(item_pause)
                menu.Items.Add(item_stop)
                menu.Items.Add(sep2)
                menu.Items.Add(item_exit)

                def _on_menu_opening(_s: Any, _e: Any) -> None:
                    try:
                        st = self._get_render_status() or {}
                        running = bool(st.get("running"))
                        paused = bool(st.get("paused"))
                        item_pause.Enabled = running
                        item_pause.Text = "Продолжить рендер" if paused else "Пауза рендера"
                        item_stop.Enabled = running
                    except Exception:
                        pass

                menu.Opening += _on_menu_opening

                ni = WinForms.NotifyIcon()
                icon_gdi = None
                if self._icon_path.exists():
                    icon_gdi = System.Drawing.Icon(str(self._icon_path))
                    ni.Icon = icon_gdi
                else:
                    ni.Icon = System.Drawing.SystemIcons.Application
                ni.Text = self._title[:63]
                ni.ContextMenuStrip = menu
                ni.Visible = True

                def _on_mouse_click(_s: Any, e: Any) -> None:
                    try:
                        if e.Button == WinForms.MouseButtons.Left:
                            self._trigger_show()
                    except Exception:
                        pass

                ni.MouseClick += _on_mouse_click

                pending_balloon: tuple[str, str, int] | None = None
                with self._lock:
                    if self._disposed:
                        try:
                            ni.Visible = False
                            ni.Dispose()
                            menu.Dispose()
                            if icon_gdi is not None:
                                icon_gdi.Dispose()
                            if bold_font is not None:
                                bold_font.Dispose()
                        except Exception:
                            pass
                        return
                    self._menu = menu
                    self._icon_gdi = icon_gdi
                    self._bold_font = bold_font
                    self._notify_icon = ni
                    self._created = True
                    pending_balloon = self._pending_balloon
                    self._pending_balloon = None

                if pending_balloon is not None:
                    t, msg, ms = pending_balloon
                    try:
                        ni.ShowBalloonTip(int(ms), t[:63], msg[:255], WinForms.ToolTipIcon.Info)
                    except Exception:
                        pass
            except Exception:
                with self._lock:
                    self._created = False
                    self._attach_requested = False

        if self._dispatch_ui(_setup):
            return True

        # Handle not yet created (e.g. started hidden via --minimized): hook HandleCreated
        try:
            def _on_handle_created(_s: Any, _e: Any) -> None:
                self._dispatch_ui(_setup)

            native.HandleCreated += _on_handle_created
            # Also retry once shortly after in case handle was created between checks
            def _retry_when_ready() -> None:
                for _ in range(40):
                    with self._lock:
                        if self._created or self._disposed:
                            return
                    if getattr(native, "IsHandleCreated", False):
                        self._dispatch_ui(_setup)
                        return
                    time.sleep(0.15)
                with self._lock:
                    if not self._created:
                        self._attach_requested = False

            threading.Thread(target=_retry_when_ready, daemon=True).start()
            return True
        except Exception:
            with self._lock:
                self._attach_requested = False
            return False

    def update_tooltip(self, text: str) -> None:
        safe_text = (text or self._title).strip()[:63]

        def _apply() -> None:
            with self._lock:
                ni = self._notify_icon
            if ni is not None:
                try:
                    ni.Text = safe_text
                except Exception:
                    pass

        self._dispatch_ui(_apply)

    def show_balloon(self, title: str, message: str, timeout_ms: int = 3000) -> None:
        with self._lock:
            if not self._created or self._notify_icon is None:
                self._pending_balloon = (str(title), str(message), int(timeout_ms))
                return

        def _apply() -> None:
            with self._lock:
                ni = self._notify_icon
            if ni is not None:
                try:
                    import System.Windows.Forms as WinForms  # type: ignore

                    ni.ShowBalloonTip(
                        int(timeout_ms),
                        str(title)[:63],
                        str(message)[:255],
                        WinForms.ToolTipIcon.Info,
                    )
                except Exception:
                    pass

        self._dispatch_ui(_apply)

    def dispose(self) -> None:
        with self._lock:
            self._disposed = True
            ni = self._notify_icon
            menu = self._menu
            icon_gdi = self._icon_gdi
            bold_font = self._bold_font
            self._notify_icon = None
            self._menu = None
            self._icon_gdi = None
            self._bold_font = None
            self._created = False
            self._attach_requested = False
            self._pending_balloon = None
        if ni is None and menu is None and icon_gdi is None and bold_font is None:
            return

        def _cleanup() -> None:
            if ni is not None:
                try:
                    ni.Visible = False
                    ni.Dispose()
                except Exception:
                    pass
            if menu is not None:
                try:
                    menu.Dispose()
                except Exception:
                    pass
            if icon_gdi is not None:
                try:
                    icon_gdi.Dispose()
                except Exception:
                    pass
            if bold_font is not None:
                try:
                    bold_font.Dispose()
                except Exception:
                    pass

        # Use non-blocking BeginInvoke when possible to avoid shutdown deadlocks
        if not self._dispatch_ui(_cleanup):
            try:
                _cleanup()
            except Exception:
                pass
