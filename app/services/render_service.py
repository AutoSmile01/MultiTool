"""Blender RenderQueue service: projects, scene queues, runner orchestration, notifications, and PC power."""
from __future__ import annotations

import copy
import os
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

from ..config import (
    DEFAULT_OUTPUT_DIR,
    detect_blender_installations,
    load_projects,
    resolve_effective_dir,
    sanitize_filename,
    save_projects,
)
from ..render_domain import format_duration_ru, invalidate_preview_cache, scan_scene_frames
from ..render_engine import RenderQueueRunner, inspect_blend_file
from ..system_utils import cancel_pc_shutdown, put_pc_to_sleep, schedule_pc_shutdown
from ..telegram_notifier import send_telegram_message


def build_scene_output_dir(
    base_out: Path,
    blend_stem: str,
    scene_name: str,
    use_subfolder: bool,
) -> str:
    proj_stem = sanitize_filename(blend_stem)
    if use_subfolder:
        return str(base_out / proj_stem / sanitize_filename(scene_name))
    return str(base_out / proj_stem)


class RenderService:
    """Owns RenderQueue projects, Blender installations cache, render runner, and power actions."""

    def __init__(self, host_api: Any) -> None:
        self._api = host_api
        self._lock = threading.RLock()
        self._projects: list[dict[str, Any]] = load_projects()
        self._active_project_path: str = (
            str(self._projects[0].get("path") or "") if self._projects else ""
        )
        self._blender_installs_cache: list[dict[str, str]] | None = None
        self._inspecting = False
        self._last_project_load_error = ""
        self._shutdown_scheduled = False
        self._scheduled_power_kind = ""
        self._sleep_timer: threading.Timer | None = None
        self._runner = RenderQueueRunner(self._on_runner_event)

    def _on_runner_event(self, event_name: str, payload: dict[str, Any]) -> None:
        self._api._emit(event_name, payload, target="main")
        tray = getattr(self._api, "_tray", None)
        if tray is not None:
            try:
                if event_name == "scene_progress":
                    sc = str(payload.get("scene") or "")
                    done = int(payload.get("done_frames") or 0)
                    tot = int(payload.get("total_frames") or 0)
                    if payload.get("status") == "rendering" and tot > 0:
                        tray.update_tooltip(f"MultiTool · {sc} ({done}/{tot})")
                elif event_name == "render_pause_changed":
                    if payload.get("paused"):
                        tray.update_tooltip("MultiTool · Пауза рендера")
                    elif payload.get("pause_requested"):
                        tray.update_tooltip("MultiTool · Пауза после кадра")
                    else:
                        tray.update_tooltip("MultiTool · Рендер")
                elif event_name == "queue_finished":
                    tray.update_tooltip("MultiTool")
            except Exception:
                pass

    def shutdown(self) -> None:
        with self._lock:
            if self._sleep_timer is not None:
                try:
                    self._sleep_timer.cancel()
                except Exception:
                    pass
                self._sleep_timer = None
            self._scheduled_power_kind = ""
        try:
            self._runner.stop(wait=True)
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Blender Installations Cache
    # ------------------------------------------------------------------
    def get_blender_installs(self, *, force: bool = False) -> list[dict[str, str]]:
        with self._lock:
            if not force and self._blender_installs_cache is not None:
                return list(self._blender_installs_cache)
        installs = detect_blender_installations()
        with self._lock:
            self._blender_installs_cache = list(installs)
        return installs

    # ------------------------------------------------------------------
    # Snapshots & State
    # ------------------------------------------------------------------
    def get_projects_snapshot(self) -> list[dict[str, Any]]:
        with self._lock:
            return copy.deepcopy(self._projects)

    def get_project_by_path(self, blend_path: str) -> dict[str, Any] | None:
        target = str(blend_path or "").strip().lower()
        if not target:
            return None
        with self._lock:
            for p in self._projects:
                if str(p.get("path") or "").lower() == target:
                    return copy.deepcopy(p)
        return None

    def get_active_project(self) -> dict[str, Any] | None:
        with self._lock:
            if not self._projects:
                return None
            if self._active_project_path:
                target = self._active_project_path.lower()
                for p in self._projects:
                    if str(p.get("path") or "").lower() == target:
                        return copy.deepcopy(p)
            return copy.deepcopy(self._projects[0])

    def is_inspecting(self) -> bool:
        with self._lock:
            return bool(self._inspecting)

    def get_last_project_load_error(self) -> str:
        with self._lock:
            return self._last_project_load_error

    def is_shutdown_scheduled(self) -> bool:
        with self._lock:
            return bool(self._shutdown_scheduled or self._sleep_timer is not None)

    def get_scheduled_power_kind(self) -> str:
        with self._lock:
            if self._shutdown_scheduled:
                return "shutdown"
            if self._sleep_timer is not None:
                return "sleep"
            return self._scheduled_power_kind

    def get_render_status(self) -> dict[str, Any]:
        return self._runner.get_status()

    # ------------------------------------------------------------------
    # PC Power Actions (Single Source of Truth)
    # ------------------------------------------------------------------
    def schedule_pc_shutdown_action(self, delay_sec: int = 60) -> dict[str, Any]:
        res = schedule_pc_shutdown(delay_sec)
        if res.get("ok"):
            with self._lock:
                self._shutdown_scheduled = True
                self._scheduled_power_kind = "shutdown"
            self._api._emit(
                "shutdown_state_changed",
                {
                    "scheduled": True,
                    "kind": "shutdown",
                    "delay_sec": int(res.get("delay_sec", delay_sec)),
                },
                target="all",
            )
        return res

    def put_pc_to_sleep_action(self, delay_sec: float = 1.5) -> dict[str, Any]:
        delay = max(0.2, min(60.0, float(delay_sec)))
        with self._lock:
            if self._sleep_timer is not None:
                try:
                    self._sleep_timer.cancel()
                except Exception:
                    pass
                self._sleep_timer = None

            def _do_sleep() -> None:
                with self._lock:
                    self._sleep_timer = None
                    if not self._shutdown_scheduled:
                        self._scheduled_power_kind = ""
                self._api._emit(
                    "shutdown_state_changed",
                    {"scheduled": False, "kind": ""},
                    target="all",
                )
                put_pc_to_sleep()

            t = threading.Timer(delay, _do_sleep)
            t.daemon = True
            self._sleep_timer = t
            self._scheduled_power_kind = "sleep"
            t.start()
        self._api._emit(
            "shutdown_state_changed",
            {"scheduled": True, "kind": "sleep", "delay_sec": int(round(delay))},
            target="all",
        )
        return {"ok": True, "message": f"ПК перейдёт в режим сна через {delay:.0f} сек"}

    def cancel_pc_shutdown_action(self) -> dict[str, Any]:
        cancelled_sleep = False
        with self._lock:
            if self._sleep_timer is not None:
                try:
                    self._sleep_timer.cancel()
                except Exception:
                    pass
                self._sleep_timer = None
                cancelled_sleep = True
            self._shutdown_scheduled = False
            self._scheduled_power_kind = ""
        res = cancel_pc_shutdown()
        self._api._emit("shutdown_state_changed", {"scheduled": False, "kind": ""}, target="all")
        if cancelled_sleep and not res.get("ok"):
            return {"ok": True, "message": "Запланированный сон отменён"}
        return res

    # ------------------------------------------------------------------
    # Project Loading & Scene Management
    # ------------------------------------------------------------------
    def load_blend_project(self, blend_path: str) -> dict[str, Any]:
        if self._runner.get_status().get("running"):
            return {"ok": False, "error": "Сначала останови текущий рендер"}

        path = Path(str(blend_path).strip())
        if not path.is_file():
            return {"ok": False, "error": f"Файл не найден: {blend_path}"}
        if path.suffix.lower() != ".blend":
            return {"ok": False, "error": "Выбери файл проекта с расширением .blend"}

        cur_settings = self._api.get_settings_snapshot()
        blender_path = str(cur_settings.get("blender_path") or "").strip()
        if not blender_path or not Path(blender_path).is_file():
            return {
                "ok": False,
                "error": "Не указан путь к blender.exe. Открой «Настройки / Blender и папки» и укажи путь.",
            }

        with self._lock:
            if self._inspecting:
                return {"ok": False, "error": "Уже загружается другой проект, подожди пару секунд"}
            self._inspecting = True
            self._last_project_load_error = ""

        resolved_blend = str(path.resolve())
        self._api._emit("project_loading", {"blend_path": resolved_blend, "name": path.name})

        def _worker() -> None:
            try:
                res = inspect_blend_file(blender_path, resolved_blend)
                if not res.get("ok"):
                    err_msg = str(res.get("error") or "Ошибка чтения .blend")
                    with self._lock:
                        self._last_project_load_error = err_msg
                    self._api._emit("project_load_error", {"error": err_msg})
                    self._api._tg_bot.on_project_load_error(err_msg)
                    return

                s_snap = self._api.get_settings_snapshot()
                base_out = resolve_effective_dir(s_snap.get("output_base_dir"), DEFAULT_OUTPUT_DIR)
                use_sub = bool(s_snap.get("auto_subfolder_per_scene", True))

                with self._lock:
                    saved_entry = next(
                        (p for p in self._projects if p.get("path", "").lower() == resolved_blend.lower()),
                        None,
                    )
                    saved_entry = copy.deepcopy(saved_entry) if saved_entry else None

                saved_scenes_map: dict[str, dict[str, Any]] = {}
                if saved_entry and isinstance(saved_entry.get("scenes"), list):
                    for s in saved_entry["scenes"]:
                        if isinstance(s, dict) and s.get("name"):
                            saved_scenes_map[str(s["name"])] = s

                merged_scenes: list[dict[str, Any]] = []
                for sc in res.get("scenes") or []:
                    sc_name = str(sc["name"])
                    prev = saved_scenes_map.get(sc_name)
                    default_dir = build_scene_output_dir(base_out, path.stem, sc_name, use_sub)
                    out_dir = str(prev["output_dir"]) if (prev and prev.get("output_dir")) else default_dir
                    merged_scenes.append(
                        {
                            **sc,
                            "enabled": bool(prev["enabled"]) if prev and "enabled" in prev else True,
                            "output_dir": out_dir,
                            "frame_start": sc["frame_start"],
                            "frame_end": sc["frame_end"],
                            "frame_step": sc["frame_step"],
                        }
                    )

                if saved_entry and isinstance(saved_entry.get("scenes"), list):
                    order = [str(s.get("name")) for s in saved_entry["scenes"] if isinstance(s, dict)]
                    order_map = {n: i for i, n in enumerate(order)}
                    merged_scenes.sort(key=lambda item: order_map.get(item["name"], 9999))

                project_record = {
                    "path": resolved_blend,
                    "name": path.name,
                    "blender_version": res.get("blender_version", ""),
                    "active_scene": res.get("active_scene", ""),
                    "scene_count": len(merged_scenes),
                    "updated_at": datetime.now().strftime("%d.%m.%Y %H:%M"),
                    "scenes": merged_scenes,
                }

                with self._lock:
                    self._projects = [
                        p for p in self._projects if p.get("path", "").lower() != resolved_blend.lower()
                    ]
                    self._projects.insert(0, project_record)
                    self._projects = self._projects[:25]
                    self._active_project_path = resolved_blend
                    self._last_project_load_error = ""
                    save_projects(self._projects)
                    projects_snap = copy.deepcopy(self._projects)

                invalidate_preview_cache()
                self._api._emit(
                    "project_loaded",
                    {"project": copy.deepcopy(project_record), "projects": projects_snap},
                )
                self._api._tg_bot.on_project_loaded(project_record)
            finally:
                with self._lock:
                    self._inspecting = False

        threading.Thread(target=_worker, daemon=True, name="MultiTool-InspectBlend").start()
        return {"ok": True, "loading": True}

    def save_project_scenes(
        self,
        blend_path: str,
        scenes: list[dict[str, Any]],
        *,
        notify_ui: bool = False,
    ) -> dict[str, Any]:
        if not blend_path or not isinstance(scenes, list):
            return {"ok": False, "error": "Неверные данные сцен"}
        found = False
        with self._lock:
            for p in self._projects:
                if p.get("path", "").lower() == blend_path.lower():
                    p["scenes"] = copy.deepcopy(scenes)
                    p["scene_count"] = len(scenes)
                    found = True
                    break
            if not found:
                return {"ok": False, "error": "Проект не найден в списке"}
            save_projects(self._projects)
            projects_snap = copy.deepcopy(self._projects)
        invalidate_preview_cache()
        if notify_ui:
            self._api._emit(
                "project_scenes_updated",
                {"blend_path": blend_path, "scenes": copy.deepcopy(scenes), "projects": projects_snap},
                target="main",
            )
        return {"ok": True}

    def delete_recent_project(self, blend_path: str) -> dict[str, Any]:
        target_low = str(blend_path).lower()
        with self._lock:
            self._projects = [
                p for p in self._projects if p.get("path", "").lower() != target_low
            ]
            if self._active_project_path.lower() == target_low:
                self._active_project_path = (
                    str(self._projects[0].get("path") or "") if self._projects else ""
                )
            save_projects(self._projects)
            snap = copy.deepcopy(self._projects)
        invalidate_preview_cache()
        return {"ok": True, "projects": snap}

    def apply_base_folder_to_scenes(
        self, blend_path: str, scenes: list[dict[str, Any]]
    ) -> dict[str, Any]:
        s_snap = self._api.get_settings_snapshot()
        base_out = resolve_effective_dir(s_snap.get("output_base_dir"), DEFAULT_OUTPUT_DIR)
        use_sub = bool(s_snap.get("auto_subfolder_per_scene", True))
        stem = Path(blend_path).stem
        updated = []
        for sc in scenes:
            sc_copy = dict(sc)
            sc_copy["output_dir"] = build_scene_output_dir(
                base_out, stem, str(sc.get("name", "scene")), use_sub
            )
            updated.append(sc_copy)
        self.save_project_scenes(blend_path, updated)
        return {"ok": True, "scenes": updated}

    # ------------------------------------------------------------------
    # Render Start / Control
    # ------------------------------------------------------------------
    def start_active_render_remote(self) -> dict[str, Any]:
        if self.is_inspecting():
            return {"ok": False, "error": "Дождись окончания загрузки проекта"}
        proj = self.get_active_project()
        if not proj:
            return {"ok": False, "error": "Проект не выбран. Сначала выбери .blend файл."}
        scenes = proj.get("scenes") or []
        if not scenes:
            return {"ok": False, "error": "В проекте нет сцен. Попробуй перечитать .blend."}
        return self.start_render(proj["path"], scenes, {})

    def _make_render_callbacks(
        self,
        blend_path: str,
        *,
        partial_frames: bool = False,
    ) -> tuple[Any, Any]:
        def _on_scene_done(info: dict[str, Any]) -> None:
            cur_s = self._api.get_settings_snapshot()
            if not cur_s.get("telegram_enabled"):
                return
            token = str(cur_s.get("telegram_bot_token") or "")
            chat_id = str(cur_s.get("telegram_chat_id") or "")
            if not token or not chat_id:
                return

            # Send Telegram notifications asynchronously so the next scene starts immediately
            def _notify_scene() -> None:
                if cur_s.get("telegram_notify_each_scene"):
                    prefix = "Дорендер сцены готов" if partial_frames else "Сцена готова"
                    msg = (
                        f"{prefix}: {info['scene']}\n"
                        f"Проект: {Path(blend_path).name}\n"
                        f"Кадров: {info['frames']} | Время: {format_duration_ru(info['elapsed'])}\n"
                        f"Папка: {info['output_dir']}"
                    )
                    send_telegram_message(token, chat_id, msg)
                if cur_s.get("telegram_send_preview_on_scene"):
                    self._api._tg_bot.send_latest_preview(
                        token,
                        chat_id,
                        preferred_dir=str(info.get("output_dir") or ""),
                        extra_caption=f"Сцена готова: {info['scene']} ({info['frames']} к.)",
                        notify_chat_on_error=False,
                    )

            threading.Thread(target=_notify_scene, daemon=True, name="MultiTool-TGSceneNotify").start()

        def _on_queue_done(summary: dict[str, Any]) -> None:
            cur_s = self._api.get_settings_snapshot()
            completed = summary.get("completed") or []
            failed = summary.get("failed") or []
            stopped = bool(summary.get("stopped"))
            elapsed_str = format_duration_ru(float(summary.get("total_elapsed", 0)))

            after = str(cur_s.get("after_finish") or "sound")
            # Do not put PC to sleep or shut down if any scene failed or if this was a partial frame re-render
            all_ok = (not stopped) and bool(completed) and (not failed)
            will_sleep = all_ok and (not partial_frames) and after == "sleep"
            will_shutdown = all_ok and (not partial_frames) and after == "shutdown"

            # Schedule shutdown BEFORE Telegram so the Cancel button works immediately;
            # for sleep, send Telegram first so the network message is delivered before sleep starts.
            if will_shutdown:
                shut_res = self.schedule_pc_shutdown_action(60)
                if not shut_res.get("ok"):
                    will_shutdown = False
            elif not will_sleep and not stopped and completed:
                if after == "sound" and os.name == "nt":
                    try:
                        import winsound

                        winsound.MessageBeep(winsound.MB_ICONASTERISK)
                    except Exception:
                        pass
                elif after == "open_folder":
                    try:
                        self._api.open_folder(completed[0]["output_dir"])
                    except Exception:
                        pass

            if cur_s.get("telegram_enabled"):
                should_notify = not (
                    failed and not cur_s.get("telegram_notify_on_error", True) and not completed
                )
                if should_notify:
                    token = str(cur_s.get("telegram_bot_token") or "")
                    chat_id = str(cur_s.get("telegram_chat_id") or "")
                    if stopped:
                        header = "Дорендер остановлен вручную" if partial_frames else "Рендер остановлен вручную"
                    elif failed and completed:
                        header = "Дорендер завершён с ошибками" if partial_frames else "Рендер завершён с ошибками"
                    elif failed:
                        header = "Ошибка дорендера" if partial_frames else "Ошибка рендера"
                    else:
                        header = "Дорендер кадров завершён" if partial_frames else "Рендер полностью завершён"

                    lines = [
                        f"{header}: {summary.get('blend_name', '')}",
                        f"Готово сцен: {len(completed)} | Ошибок: {len(failed)}",
                        f"Общее время: {elapsed_str}",
                    ]
                    if completed:
                        lines.append("")
                        lines.append("Отрендерено:")
                        for item in completed[:10]:
                            lines.append(
                                f"- {item['scene']} ({item['frames']} к., {format_duration_ru(item['elapsed'])})"
                            )
                    if failed:
                        lines.append("")
                        lines.append("Ошибки:")
                        for item in failed[:5]:
                            lines.append(f"- {item['scene']}: {item['error']}")
                        if after in ("sleep", "shutdown") and not partial_frames:
                            lines.append("")
                            lines.append("Питание ПК: автодействие отменено из-за ошибок в очереди.")
                    if will_sleep:
                        lines.append("")
                        lines.append("Действие после рендера: ПК уходит в сон через 15 сек.")
                    elif will_shutdown:
                        lines.append("")
                        lines.append("Действие после рендера: ПК выключится через 60 сек.")

                    reply_markup = None
                    if cur_s.get("telegram_remote_enabled", True):
                        reply_markup = self._api._tg_bot.build_queue_done_keyboard(
                            has_completed=bool(completed),
                            will_shutdown=(will_shutdown or will_sleep),
                        )
                    tg_res = send_telegram_message(
                        token, chat_id, "\n".join(lines), reply_markup=reply_markup
                    )
                    self._api._emit("telegram_result", tg_res, target="main")

            if will_sleep:
                self.put_pc_to_sleep_action(delay_sec=15.0)
            elif hasattr(self._api, "_tg_bot") and hasattr(self._api._tg_bot, "on_render_finished"):
                try:
                    self._api._tg_bot.on_render_finished()
                except Exception:
                    pass

        return _on_scene_done, _on_queue_done

    def start_render(
        self,
        blend_path: str,
        scenes: list[dict[str, Any]],
        render_overrides: dict[str, Any],
    ) -> dict[str, Any]:
        if self.is_inspecting():
            return {"ok": False, "error": "Дождись окончания загрузки проекта"}
        if self._runner.get_status().get("running"):
            return {"ok": False, "error": "Рендер уже запущен"}
        selected = [s for s in (scenes or []) if s.get("enabled")]
        if not selected:
            return {"ok": False, "error": "Отметь галочкой хотя бы одну сцену"}
        if not blend_path or not Path(blend_path).is_file():
            return {"ok": False, "error": "Файл .blend не найден"}

        cur_settings = self._api.get_settings_snapshot()
        blender_path = str(cur_settings.get("blender_path") or "").strip()
        if not blender_path or not Path(blender_path).is_file():
            return {"ok": False, "error": "Не указан путь к blender.exe"}

        with self._lock:
            self._active_project_path = blend_path
        self.save_project_scenes(blend_path, scenes)
        if isinstance(render_overrides, dict) and render_overrides:
            self._api.update_settings(render_overrides)

        settings_snap = self._api.get_settings_snapshot()
        blender_path = str(settings_snap.get("blender_path") or "").strip()

        if hasattr(self._api, "unload_whisper_if_idle"):
            try:
                self._api.unload_whisper_if_idle()
            except Exception:
                pass
        if hasattr(self._api, "unload_upscaler_if_idle"):
            try:
                self._api.unload_upscaler_if_idle()
            except Exception:
                pass

        on_scene_done, on_queue_done = self._make_render_callbacks(
            blend_path, partial_frames=False
        )

        def _before_start() -> None:
            proj = self.get_active_project()
            self._api._emit(
                "render_started",
                {
                    "blend_path": blend_path,
                    "blend_name": Path(blend_path).name,
                    "project": proj,
                },
                target="main",
            )
            tray = getattr(self._api, "_tray", None)
            if tray is not None:
                tray.update_tooltip(f"MultiTool · Рендер {Path(blend_path).name}")

        return self._runner.start(
            blender_path=blender_path,
            blend_path=blend_path,
            scenes=selected,
            render_settings=settings_snap,
            on_before_thread_start=_before_start,
            on_scene_done=on_scene_done,
            on_queue_done=on_queue_done,
        )

    def toggle_pause(self) -> dict[str, Any]:
        return self._runner.toggle_pause()

    def stop_render(self) -> dict[str, Any]:
        return self._runner.stop()

    # ------------------------------------------------------------------
    # Frame Checker & Selective Gap Re-rendering
    # ------------------------------------------------------------------
    def check_scene_frames(
        self,
        output_dir: str,
        frame_start: int,
        frame_end: int,
        frame_step: int = 1,
        scene_name: str = "",
    ) -> dict[str, Any]:
        return scan_scene_frames(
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
        if self.is_inspecting():
            return {"ok": False, "error": "Дождись окончания загрузки проекта"}
        if self._runner.get_status().get("running"):
            return {"ok": False, "error": "Рендер уже запущен"}
        clean_frames = sorted(set(int(f) for f in (frames_list or [])))
        if not clean_frames:
            return {"ok": False, "error": "Список кадров для дорендера пуст"}
        if not isinstance(scene_data, dict) or not scene_data.get("name"):
            return {"ok": False, "error": "Не указана сцена для дорендера"}
        if not blend_path or not Path(blend_path).is_file():
            return {"ok": False, "error": "Файл .blend не найден"}

        cur_settings = self._api.get_settings_snapshot()
        blender_path = str(cur_settings.get("blender_path") or "").strip()
        if not blender_path or not Path(blender_path).is_file():
            return {"ok": False, "error": "Не указан путь к blender.exe"}

        if isinstance(render_overrides, dict) and render_overrides:
            self._api.update_settings(render_overrides)

        settings_snap = self._api.get_settings_snapshot()
        blender_path = str(settings_snap.get("blender_path") or "").strip()

        if hasattr(self._api, "unload_whisper_if_idle"):
            try:
                self._api.unload_whisper_if_idle()
            except Exception:
                pass
        if hasattr(self._api, "unload_upscaler_if_idle"):
            try:
                self._api.unload_upscaler_if_idle()
            except Exception:
                pass

        scene_job = dict(scene_data)
        scene_job["enabled"] = True
        scene_job["frames_list"] = clean_frames

        with self._lock:
            self._active_project_path = blend_path

        on_scene_done, on_queue_done = self._make_render_callbacks(
            blend_path, partial_frames=True
        )

        def _before_start() -> None:
            proj = self.get_active_project()
            self._api._emit(
                "render_started",
                {
                    "blend_path": blend_path,
                    "blend_name": Path(blend_path).name,
                    "project": proj,
                    "partial_frames": True,
                },
                target="main",
            )
            tray = getattr(self._api, "_tray", None)
            if tray is not None:
                tray.update_tooltip(
                    f"MultiTool · Дорендер {scene_job['name']} ({len(clean_frames)} к.)"
                )

        return self._runner.start(
            blender_path=blender_path,
            blend_path=blend_path,
            scenes=[scene_job],
            render_settings=settings_snap,
            on_before_thread_start=_before_start,
            on_scene_done=on_scene_done,
            on_queue_done=on_queue_done,
        )
