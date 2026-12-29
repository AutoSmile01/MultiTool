"""Blender RenderQueue service: projects, scene queues, runner orchestration, notifications, and PC power."""
from __future__ import annotations

import copy
import os
import threading
import time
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
from ..system_utils import (
    cancel_pc_shutdown,
    put_pc_to_sleep,
    schedule_pc_restart,
    schedule_pc_shutdown,
)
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
        self._power_lock = threading.RLock()
        self._projects: list[dict[str, Any]] = load_projects()
        self._active_project_path: str = (
            str(self._projects[0].get("path") or "") if self._projects else ""
        )
        self._blender_installs_cache: list[dict[str, str]] | None = None
        self._inspecting = False
        self._starting_render = False
        self._last_project_load_error = ""
        self._shutdown_scheduled = False
        self._scheduled_power_kind = ""
        self._power_execute_at = 0.0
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
            self._power_execute_at = 0.0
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
        return bool(self.get_power_state().get("scheduled"))

    def get_scheduled_power_kind(self) -> str:
        return str(self.get_power_state().get("kind") or "")

    def get_power_state(self) -> dict[str, Any]:
        now = time.time()
        with self._lock:
            if (
                self._shutdown_scheduled
                and self._power_execute_at > 0.0
                and now > self._power_execute_at + 2.0
            ):
                self._shutdown_scheduled = False
                if self._sleep_timer is None:
                    self._scheduled_power_kind = ""
                    self._power_execute_at = 0.0
            scheduled = bool(self._shutdown_scheduled or self._sleep_timer is not None)
            kind = ""
            if self._shutdown_scheduled:
                kind = self._scheduled_power_kind or "shutdown"
            elif self._sleep_timer is not None:
                kind = "sleep"
            execute_at = float(self._power_execute_at) if scheduled else 0.0
            remaining = max(0, int(round(execute_at - now))) if (scheduled and execute_at > 0.0) else 0
            return {
                "scheduled": scheduled,
                "kind": kind,
                "execute_at": round(execute_at, 3) if execute_at > 0.0 else 0.0,
                "remaining_sec": remaining,
            }

    def get_render_status(self) -> dict[str, Any]:
        return self._runner.get_status()

    # ------------------------------------------------------------------
    # PC Power Actions (Single Source of Truth)
    # ------------------------------------------------------------------
    def _clear_pending_power_locked(self) -> bool:
        had_sleep = False
        if self._sleep_timer is not None:
            try:
                self._sleep_timer.cancel()
            except Exception:
                pass
            self._sleep_timer = None
            had_sleep = True
        had_shut = bool(self._shutdown_scheduled)
        self._shutdown_scheduled = False
        self._scheduled_power_kind = ""
        self._power_execute_at = 0.0
        return had_sleep or had_shut

    def schedule_pc_power_action(self, action: str, delay_sec: int = 60) -> dict[str, Any]:
        act = str(action or "").strip().lower()
        if act not in ("shutdown", "restart", "sleep"):
            return {"ok": False, "error": "Неизвестное действие питания ПК"}
        try:
            raw_delay = int(round(float(delay_sec)))
        except (TypeError, ValueError):
            return {"ok": False, "error": "Некорректное время таймера"}

        if act == "sleep":
            delay = max(1, min(86400, raw_delay))
            return self.put_pc_to_sleep_action(delay_sec=float(delay))

        delay = max(5, min(86400, raw_delay))
        with self._power_lock:
            # Cancel any previous Windows shutdown/restart or sleep timer so Windows does not return error 1190
            with self._lock:
                had_prev_shut = bool(self._shutdown_scheduled)
                had_prev_any = self._clear_pending_power_locked()
            if had_prev_shut:
                cancel_pc_shutdown()

            res = schedule_pc_restart(delay) if act == "restart" else schedule_pc_shutdown(delay)
            if not res.get("ok"):
                # Retry once after cancelling any external/pre-existing Windows shutdown (error 1190)
                cancel_pc_shutdown()
                res = schedule_pc_restart(delay) if act == "restart" else schedule_pc_shutdown(delay)

            if res.get("ok"):
                actual_delay = int(res.get("delay_sec", delay))
                exec_at = time.time() + actual_delay
                with self._lock:
                    self._shutdown_scheduled = True
                    self._scheduled_power_kind = act
                    self._power_execute_at = exec_at
                payload = {
                    "scheduled": True,
                    "kind": act,
                    "delay_sec": actual_delay,
                    "execute_at": round(exec_at, 3),
                    "remaining_sec": actual_delay,
                }
                self._api._emit("shutdown_state_changed", payload, target="all")
                return {**res, **payload}

            if had_prev_any:
                self._api._emit(
                    "shutdown_state_changed",
                    {"scheduled": False, "kind": "", "execute_at": 0.0, "remaining_sec": 0},
                    target="all",
                )
            return res

    def schedule_pc_shutdown_action(self, delay_sec: int = 60) -> dict[str, Any]:
        return self.schedule_pc_power_action("shutdown", delay_sec)

    def schedule_pc_restart_action(self, delay_sec: int = 60) -> dict[str, Any]:
        return self.schedule_pc_power_action("restart", delay_sec)

    def put_pc_to_sleep_action(self, delay_sec: float = 1.5) -> dict[str, Any]:
        delay = max(0.2, min(86400.0, float(delay_sec)))
        with self._power_lock:
            with self._lock:
                had_prev_shut = bool(self._shutdown_scheduled)
                self._clear_pending_power_locked()
            if had_prev_shut:
                cancel_pc_shutdown()

            exec_at = time.time() + delay
            with self._lock:
                t_ref: list[threading.Timer | None] = [None]

                def _do_sleep() -> None:
                    with self._lock:
                        if self._sleep_timer is not t_ref[0]:
                            return
                        self._sleep_timer = None
                        if not self._shutdown_scheduled:
                            self._scheduled_power_kind = ""
                            self._power_execute_at = 0.0
                    self._api._emit(
                        "shutdown_state_changed",
                        {"scheduled": False, "kind": "", "execute_at": 0.0, "remaining_sec": 0},
                        target="all",
                    )
                    put_pc_to_sleep()

                t = threading.Timer(delay, _do_sleep)
                t.daemon = True
                t_ref[0] = t
                self._sleep_timer = t
                self._scheduled_power_kind = "sleep"
                self._power_execute_at = exec_at
                t.start()
            delay_int = max(1, int(round(delay)))
            payload = {
                "scheduled": True,
                "kind": "sleep",
                "delay_sec": delay_int,
                "execute_at": round(exec_at, 3),
                "remaining_sec": delay_int,
            }
            self._api._emit("shutdown_state_changed", payload, target="all")
            return {
                "ok": True,
                "message": f"ПК перейдёт в режим сна через {format_duration_ru(delay)}",
                **payload,
            }

    def cancel_pc_shutdown_action(self) -> dict[str, Any]:
        with self._power_lock:
            cancelled_sleep = False
            had_shut = False
            with self._lock:
                if self._sleep_timer is not None:
                    try:
                        self._sleep_timer.cancel()
                    except Exception:
                        pass
                    self._sleep_timer = None
                    cancelled_sleep = True
                had_shut = bool(self._shutdown_scheduled)
                self._shutdown_scheduled = False
                self._scheduled_power_kind = ""
                self._power_execute_at = 0.0
            res = cancel_pc_shutdown()
            self._api._emit(
                "shutdown_state_changed",
                {"scheduled": False, "kind": "", "execute_at": 0.0, "remaining_sec": 0},
                target="all",
            )
            if (cancelled_sleep or had_shut or res.get("ok")) and not self._runner.get_status().get("running"):
                if hasattr(self._api, "_tg_bot") and hasattr(self._api._tg_bot, "on_render_finished"):
                    try:
                        self._api._tg_bot.on_render_finished()
                    except Exception:
                        pass
            if cancelled_sleep and not res.get("ok"):
                return {"ok": True, "message": "Запланированный сон отменён"}
            return res

    # ------------------------------------------------------------------
    # Project Loading & Scene Management
    # ------------------------------------------------------------------
    def load_blend_project(self, blend_path: str, *, force_reload: bool = False) -> dict[str, Any]:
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
            if self._starting_render or self._runner.get_status().get("running"):
                return {"ok": False, "error": "Сначала останови текущий рендер"}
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
                    if prev and not force_reload:
                        try:
                            f_start = int(prev["frame_start"]) if "frame_start" in prev else int(sc["frame_start"])
                            f_end = int(prev["frame_end"]) if "frame_end" in prev else int(sc["frame_end"])
                            f_step = max(1, int(prev["frame_step"])) if "frame_step" in prev else int(sc["frame_step"])
                        except (TypeError, ValueError):
                            f_start = sc["frame_start"]
                            f_end = sc["frame_end"]
                            f_step = sc["frame_step"]
                    else:
                        f_start = sc["frame_start"]
                        f_end = sc["frame_end"]
                        f_step = sc["frame_step"]
                    merged_scenes.append(
                        {
                            **sc,
                            "enabled": bool(prev["enabled"]) if prev and "enabled" in prev else True,
                            "output_dir": out_dir,
                            "frame_start": f_start,
                            "frame_end": f_end,
                            "frame_step": f_step,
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

                if saved_entry is None:
                    stats_svc = getattr(self._api, "_stats", None)
                    if stats_svc is not None:
                        try:
                            stats_svc.record_render_project()
                        except Exception:
                            pass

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

    def clear_recent_projects(self) -> dict[str, Any]:
        is_busy = bool(self._runner.get_status().get("running"))
        with self._lock:
            is_busy = is_busy or bool(self._starting_render or self._inspecting)
            before = len(self._projects)
            kept_active = False
            if is_busy and self._active_project_path:
                active_low = self._active_project_path.lower()
                self._projects = [
                    p for p in self._projects if p.get("path", "").lower() == active_low
                ]
                kept_active = bool(self._projects)
            else:
                self._projects = []
                self._active_project_path = ""
            removed = max(0, before - len(self._projects))
            save_projects(self._projects)
            snap = copy.deepcopy(self._projects)
        invalidate_preview_cache()
        return {
            "ok": True,
            "projects": snap,
            "removed": removed,
            "kept_active": kept_active,
        }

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
            stats_svc = getattr(self._api, "_stats", None)
            if stats_svc is not None:
                try:
                    stats_svc.record_render_scene(
                        frames=int(info.get("frames") or 0),
                        elapsed_sec=float(info.get("elapsed") or 0.0),
                        partial=partial_frames,
                    )
                except Exception:
                    pass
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

            stopped_frames = int(summary.get("stopped_frames") or 0)
            stopped_elapsed = float(summary.get("stopped_elapsed") or 0.0)
            if stopped_frames > 0:
                stats_svc = getattr(self._api, "_stats", None)
                if stats_svc is not None:
                    try:
                        stats_svc.record_render_partial_progress(stopped_frames, stopped_elapsed)
                    except Exception:
                        pass

            if completed:
                stats_svc = getattr(self._api, "_stats", None)
                if stats_svc is not None:
                    try:
                        stats_svc.record_render_job(len(completed))
                    except Exception:
                        pass

            after = str(cur_s.get("after_finish") or "sound")
            # Do not put PC to sleep, restart or shut down if any scene failed or if this was a partial frame re-render
            all_ok = (not stopped) and bool(completed) and (not failed)
            will_sleep = all_ok and (not partial_frames) and after == "sleep"
            will_restart = all_ok and (not partial_frames) and after == "restart"
            will_shutdown = all_ok and (not partial_frames) and after == "shutdown"

            # Schedule shutdown/restart BEFORE Telegram so the Cancel button works immediately;
            # for sleep, send Telegram first so the network message is delivered before sleep starts.
            if will_shutdown:
                shut_res = self.schedule_pc_shutdown_action(60)
                if not shut_res.get("ok"):
                    will_shutdown = False
            elif will_restart:
                rst_res = self.schedule_pc_restart_action(60)
                if not rst_res.get("ok"):
                    will_restart = False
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
                        if after in ("sleep", "restart", "shutdown") and not partial_frames:
                            lines.append("")
                            lines.append("Питание ПК: автодействие отменено из-за ошибок в очереди.")
                    if will_sleep:
                        lines.append("")
                        lines.append("Действие после рендера: ПК уходит в сон через 15 сек.")
                    elif will_restart:
                        lines.append("")
                        lines.append("Действие после рендера: ПК перезагрузится через 60 сек.")
                    elif will_shutdown:
                        lines.append("")
                        lines.append("Действие после рендера: ПК выключится через 60 сек.")

                    reply_markup = None
                    if cur_s.get("telegram_remote_enabled", True):
                        reply_markup = self._api._tg_bot.build_queue_done_keyboard(
                            has_completed=bool(completed),
                            will_shutdown=(will_shutdown or will_restart or will_sleep),
                        )
                    if will_sleep:
                        # Schedule sleep timer BEFORE sending the Telegram Cancel button so immediate clicks cancel cleanly
                        self.put_pc_to_sleep_action(delay_sec=18.0)
                    tg_res = send_telegram_message(
                        token, chat_id, "\n".join(lines), reply_markup=reply_markup
                    )
                    self._api._emit("telegram_result", tg_res, target="main")
                elif will_sleep:
                    self.put_pc_to_sleep_action(delay_sec=15.0)
            elif will_sleep:
                self.put_pc_to_sleep_action(delay_sec=15.0)

            if not will_sleep and not will_shutdown and not will_restart:
                if hasattr(self._api, "_tg_bot") and hasattr(self._api._tg_bot, "on_render_finished"):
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
        selected = [s for s in (scenes or []) if s.get("enabled")]
        if not selected:
            return {"ok": False, "error": "Отметь галочкой хотя бы одну сцену"}
        if not blend_path or not Path(blend_path).is_file():
            return {"ok": False, "error": "Файл .blend не найден"}

        cur_settings = self._api.get_settings_snapshot()
        blender_path = str(cur_settings.get("blender_path") or "").strip()
        if not blender_path or not Path(blender_path).is_file():
            return {"ok": False, "error": "Не указан путь к blender.exe"}

        upscaler = getattr(self._api, "_upscaler", None)
        if upscaler is not None:
            up_running_fn = getattr(upscaler, "is_batch_running", None) or getattr(upscaler, "is_busy", None)
            eff_dev = str(
                (render_overrides or {}).get("cycles_device")
                or cur_settings.get("cycles_device")
                or "keep"
            ).upper()
            if callable(up_running_fn) and up_running_fn() and eff_dev != "CPU":
                return {
                    "ok": False,
                    "error": "Сейчас выполняется AI-апскейл на GPU. Дождись его окончания или останови апскейл перед рендером.",
                }

        with self._lock:
            if self._inspecting:
                return {"ok": False, "error": "Дождись окончания загрузки проекта"}
            if self._starting_render or self._runner.get_status().get("running"):
                return {"ok": False, "error": "Рендер уже запущен"}
            self._starting_render = True

        try:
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
        finally:
            with self._lock:
                self._starting_render = False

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
        try:
            clean_frames = sorted(set(int(f) for f in (frames_list or [])))
        except (TypeError, ValueError):
            return {"ok": False, "error": "Некорректный список кадров для дорендера"}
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

        upscaler = getattr(self._api, "_upscaler", None)
        if upscaler is not None:
            up_running_fn = getattr(upscaler, "is_batch_running", None) or getattr(upscaler, "is_busy", None)
            eff_dev = str(
                (render_overrides or {}).get("cycles_device")
                or cur_settings.get("cycles_device")
                or "keep"
            ).upper()
            if callable(up_running_fn) and up_running_fn() and eff_dev != "CPU":
                return {
                    "ok": False,
                    "error": "Сейчас выполняется AI-апскейл на GPU. Дождись его окончания или останови апскейл перед рендером.",
                }

        with self._lock:
            if self._inspecting:
                return {"ok": False, "error": "Дождись окончания загрузки проекта"}
            if self._starting_render or self._runner.get_status().get("running"):
                return {"ok": False, "error": "Рендер уже запущен"}
            self._starting_render = True

        try:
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
        finally:
            with self._lock:
                self._starting_render = False
