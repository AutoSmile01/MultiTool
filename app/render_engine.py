from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable

from .config import DATA_DIR, sanitize_filename
from .render_domain import invalidate_preview_cache, no_window_flags
from .system_utils import assign_proc_to_job, create_kill_on_close_job

SCRIPTS_DIR = Path(__file__).resolve().parent / "blender_scripts"
INSPECT_SCRIPT = SCRIPTS_DIR / "inspect_blend.py"
RENDER_SCRIPT = SCRIPTS_DIR / "render_scene.py"

_SAMPLE_RE = re.compile(r"Sample\s+(\d+)/(\d+)", re.IGNORECASE)
_FRAME_RE = re.compile(r"Fra:(-?\d+)")
_REMAINING_RE = re.compile(r"Remaining:\s*([0-9:.]+)")
# Supports both MM:SS.ss and HH:MM:SS.ss, with optional whitespace after Time:
_TIME_RE = re.compile(r"Time:\s*(?:(\d+):)?(\d+):(\d+(?:\.\d+)?)")
_SAVED_RE = re.compile(r"Saved:\s*'(.+)'\s*$")
_APPEND_FRAME_RE = re.compile(r"Append frame\s+(-?\d+)", re.IGNORECASE)
_IGNORED_TAIL_LINES = {"blender quit", "read blend:"}
_VIDEO_FILE_FORMATS = {"FFMPEG", "AVI_JPEG", "AVI_RAW"}


def _blender_env() -> dict[str, str]:
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def _parse_time_match(m: re.Match[str]) -> float:
    hours = int(m.group(1)) if m.group(1) is not None else 0
    minutes = int(m.group(2))
    secs = float(m.group(3))
    return round(hours * 3600 + minutes * 60 + secs, 2)


def _extract_meaningful_error(lines: list[str], returncode: int) -> str:
    for ln in reversed(lines):
        low = ln.strip().lower()
        if not low or low in _IGNORED_TAIL_LINES or low.startswith("tbbmalloc:"):
            continue
        return ln.strip()
    return f"Blender завершился с кодом {returncode}"


def _cleanup_stale_run_dirs() -> None:
    try:
        for child in DATA_DIR.glob("rq_run_*"):
            if child.is_dir():
                shutil.rmtree(child, ignore_errors=True)
    except Exception:
        pass


def inspect_blend_file(blender_path: str, blend_path: str, timeout: int = 90) -> dict[str, Any]:
    """Run Blender in background mode (with autoexec disabled) to read scene metadata."""
    exe = Path(blender_path)
    blend = Path(blend_path)
    if not exe.is_file():
        return {"ok": False, "error": "Не найден исполняемый файл Blender (blender.exe). Укажи его в настройках."}
    if not blend.is_file():
        return {"ok": False, "error": f"Файл проекта не найден: {blend_path}"}

    with tempfile.TemporaryDirectory(prefix="rq_inspect_") as tmp:
        out_json = Path(tmp) / "inspect.json"
        cmd = [
            str(exe),
            "-b",
            "-Y",
            str(blend),
            "--python-exit-code",
            "1",
            "--python",
            str(INSPECT_SCRIPT),
            "--",
            str(out_json),
        ]
        job_handle = create_kill_on_close_job()
        proc: subprocess.Popen[str] | None = None
        stdout_text = ""
        stderr_text = ""
        returncode = -1
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=_blender_env(),
                creationflags=no_window_flags(),
            )
            assign_proc_to_job(job_handle, proc)
            stdout_text, stderr_text = proc.communicate(timeout=timeout)
            returncode = proc.returncode
        except subprocess.TimeoutExpired:
            if proc is not None:
                try:
                    proc.kill()
                except Exception:
                    pass
                try:
                    proc.communicate(timeout=3)
                except Exception:
                    pass
            return {"ok": False, "error": f"Blender слишком долго открывал проект (таймаут {timeout} сек)."}
        except Exception as exc:
            if proc is not None:
                try:
                    proc.kill()
                except Exception:
                    pass
            return {"ok": False, "error": f"Ошибка запуска Blender: {exc}"}
        finally:
            if job_handle:
                try:
                    import ctypes as _ct

                    _k32 = _ct.WinDLL("kernel32", use_last_error=True)
                    _k32.CloseHandle.argtypes = [_ct.c_void_p]
                    _k32.CloseHandle.restype = _ct.c_bool
                    _k32.CloseHandle(_ct.c_void_p(job_handle))
                except Exception:
                    pass

        if out_json.is_file():
            try:
                data = json.loads(out_json.read_text(encoding="utf-8"))
                if isinstance(data, dict) and data.get("ok"):
                    return data
            except Exception as exc:
                return {"ok": False, "error": f"Ошибка чтения данных проекта: {exc}"}

        combined_output = "\n".join(
            part for part in (stderr_text or "", stdout_text or "") if part
        )
        raw_lines = [
            ln.strip()
            for ln in combined_output.splitlines()
            if ln.strip() and not ln.strip().startswith("TBBmalloc:")
        ]
        err_tail = raw_lines[-8:]
        err_msg = "\n".join(err_tail) if err_tail else f"Код возврата Blender: {returncode}"
        return {
            "ok": False,
            "error": f"Не удалось прочитать .blend ({exe.parent.name}).\n{err_msg}",
        }


class RenderQueueRunner:
    """Manages sequential background rendering of selected Blender scenes."""

    def __init__(self, on_event: Callable[[str, dict[str, Any]], None]) -> None:
        self._on_event = on_event
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._proc: subprocess.Popen[str] | None = None
        self._job_handle = create_kill_on_close_job()
        self._running = False
        self._paused = False
        self._pause_requested = False
        self._current_is_video = False
        self._stop_requested = False
        self._pause_flag: Path | None = None
        self._stop_flag: Path | None = None
        self._status: dict[str, Any] = {
            "running": False,
            "paused": False,
            "pause_requested": False,
            "blend_path": "",
            "blend_name": "",
            "current_scene": None,
            "current_output_dir": "",
            "last_saved_file": "",
            "last_frame_time": None,
            "scene_index": 0,
            "total_scenes": 0,
            "current_frame": 0,
            "done_frames": 0,
            "total_frames": 0,
            "sample_progress": "",
            "remaining": "",
            "started_at": 0.0,
        }
        _cleanup_stale_run_dirs()

    def get_status(self) -> dict[str, Any]:
        with self._lock:
            st = dict(self._status)
            if st["running"] and st["started_at"] > 0:
                st["elapsed"] = max(0.0, time.time() - st["started_at"])
            else:
                st["elapsed"] = 0.0
            return st

    def start(
        self,
        *,
        blender_path: str,
        blend_path: str,
        scenes: list[dict[str, Any]],
        render_settings: dict[str, Any],
        on_before_thread_start: Callable[[], None] | None = None,
        on_scene_done: Callable[[dict[str, Any]], None] | None = None,
        on_queue_done: Callable[[dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            if self._running:
                return {"ok": False, "error": "Рендер уже запущен"}
            if not Path(blender_path).is_file():
                return {"ok": False, "error": "Не указан путь к blender.exe"}
            if not Path(blend_path).is_file():
                return {"ok": False, "error": "Файл .blend не найден"}
            if not scenes:
                return {"ok": False, "error": "Выбери хотя бы одну сцену для рендера"}

            self._running = True
            self._paused = False
            self._pause_requested = False
            self._current_is_video = False
            self._stop_requested = False
            self._status = {
                "running": True,
                "paused": False,
                "pause_requested": False,
                "blend_path": blend_path,
                "blend_name": Path(blend_path).name,
                "current_scene": scenes[0]["name"],
                "current_output_dir": str(scenes[0].get("output_dir") or ""),
                "last_saved_file": "",
                "last_frame_time": None,
                "scene_index": 0,
                "total_scenes": len(scenes),
                "current_frame": 0,
                "done_frames": 0,
                "total_frames": 0,
                "sample_progress": "",
                "remaining": "",
                "started_at": time.time(),
            }
        invalidate_preview_cache()

        if on_before_thread_start is not None:
            try:
                on_before_thread_start()
            except Exception:
                pass

        worker_thread = threading.Thread(
            target=self._run_worker,
            args=(blender_path, blend_path, scenes, render_settings, on_scene_done, on_queue_done),
            daemon=True,
            name="MultiTool-RenderWorker",
        )
        with self._lock:
            self._thread = worker_thread
        worker_thread.start()
        return {"ok": True}

    def toggle_pause(self) -> dict[str, Any]:
        with self._lock:
            if not self._running or self._stop_requested:
                return {"ok": False, "paused": False, "pause_requested": False}
            if self._current_is_video:
                return {
                    "ok": False,
                    "error": "Пауза недоступна при рендере видеофайла (FFMPEG/AVI)",
                    "paused": False,
                    "pause_requested": False,
                }
            self._pause_requested = not self._pause_requested
            pause_req = self._pause_requested
            if not pause_req:
                self._paused = False
                self._status["paused"] = False
            self._status["pause_requested"] = pause_req
            paused_now = self._paused
            flag = self._pause_flag

        if flag is not None:
            try:
                if pause_req:
                    flag.write_text("1", encoding="utf-8")
                elif flag.exists():
                    flag.unlink()
            except Exception:
                pass

        self._on_event(
            "render_pause_changed",
            {"paused": paused_now, "pause_requested": pause_req},
        )
        return {"ok": True, "paused": paused_now, "pause_requested": pause_req}

    def stop(self, *, wait: bool = False) -> dict[str, Any]:
        with self._lock:
            if not self._running:
                return {"ok": True}
            self._stop_requested = True
            self._paused = False
            self._pause_requested = False
            self._status["paused"] = False
            self._status["pause_requested"] = False
            stop_flag = self._stop_flag
            pause_flag = self._pause_flag
            proc = self._proc
            worker_thread = self._thread

        if stop_flag is not None:
            try:
                stop_flag.write_text("1", encoding="utf-8")
            except Exception:
                pass
        if pause_flag is not None and pause_flag.exists():
            try:
                pause_flag.unlink()
            except Exception:
                pass

        def _graceful_then_terminate(p: subprocess.Popen[str]) -> None:
            try:
                p.wait(timeout=0.6)
                return
            except subprocess.TimeoutExpired:
                pass
            try:
                if p.poll() is None:
                    p.terminate()
                    p.wait(timeout=1.5)
            except Exception:
                try:
                    if p.poll() is None:
                        p.kill()
                except Exception:
                    pass

        if proc is not None and proc.poll() is None:
            if wait:
                _graceful_then_terminate(proc)
            else:
                threading.Thread(
                    target=_graceful_then_terminate,
                    args=(proc,),
                    daemon=True,
                    name="MultiTool-RenderStopper",
                ).start()
        if wait and worker_thread is not None and worker_thread.is_alive():
            try:
                worker_thread.join(timeout=2.5)
            except Exception:
                pass
        return {"ok": True}

    def _run_worker(
        self,
        blender_path: str,
        blend_path: str,
        scenes: list[dict[str, Any]],
        render_settings: dict[str, Any],
        on_scene_done: Callable[[dict[str, Any]], None] | None,
        on_queue_done: Callable[[dict[str, Any]], None] | None,
    ) -> None:
        started_at = time.time()
        completed_scenes: list[dict[str, Any]] = []
        failed_scenes: list[dict[str, Any]] = []
        stopped = False
        partial_stopped_frames = 0
        partial_stopped_elapsed = 0.0

        run_tmp = Path(tempfile.mkdtemp(prefix="rq_run_", dir=str(DATA_DIR)))
        pause_flag = run_tmp / "pause.flag"
        stop_flag = run_tmp / "stop.flag"

        with self._lock:
            self._pause_flag = pause_flag
            self._stop_flag = stop_flag
            if self._pause_requested:
                try:
                    pause_flag.write_text("1", encoding="utf-8")
                except Exception:
                    pass
            if self._stop_requested:
                try:
                    stop_flag.write_text("1", encoding="utf-8")
                except Exception:
                    pass

        try:
            for idx, sc in enumerate(scenes, start=1):
                paused_between = False
                while True:
                    with self._lock:
                        is_stop = self._stop_requested
                        is_pause = self._pause_requested
                        if is_pause and not self._paused:
                            self._paused = True
                            self._status["paused"] = True
                            paused_between = True
                    if paused_between:
                        paused_between = False
                        self._on_event(
                            "render_pause_changed",
                            {"paused": True, "pause_requested": True},
                        )
                    if is_stop:
                        stopped = True
                        break
                    if not is_pause:
                        break
                    time.sleep(0.25)

                if stopped:
                    break

                scene_name = str(sc.get("name") or f"Scene_{idx}")
                scene_t0 = time.time()
                try:
                    raw_out_dir = str(sc.get("output_dir") or "").strip()
                    if not raw_out_dir:
                        raise ValueError("Не указана папка вывода для сцены")
                    out_dir = Path(raw_out_dir)
                    out_dir.mkdir(parents=True, exist_ok=True)

                    raw_frames_list = sc.get("frames_list")
                    frames_list: list[int] | None = None
                    if isinstance(raw_frames_list, list) and raw_frames_list:
                        frames_list = sorted(set(int(f) for f in raw_frames_list))
                        frame_start = frames_list[0]
                        frame_end = frames_list[-1]
                        frame_step = 1
                        total_frames = len(frames_list)
                    else:
                        frame_start = int(sc.get("frame_start", 1))
                        frame_end = int(sc.get("frame_end", frame_start))
                        if frame_end < frame_start:
                            frame_end = frame_start
                        frame_step = max(1, int(sc.get("frame_step", 1)))
                        total_frames = max(1, len(range(frame_start, frame_end + 1, frame_step)))

                    job_file = run_tmp / f"job_{idx}.json"
                    job_payload = {
                        "scene_name": scene_name,
                        "frame_start": frame_start,
                        "frame_end": frame_end,
                        "frame_step": frame_step,
                        "frames_list": frames_list,
                        "output_dir": str(out_dir),
                        "file_prefix": f"{sanitize_filename(scene_name)}_",
                        "override_render_settings": bool(render_settings.get("override_render_settings", True)),
                        "render_engine": render_settings.get("render_engine", "keep"),
                        "cycles_device": render_settings.get("cycles_device", "keep"),
                        "use_adaptive_sampling": bool(render_settings.get("use_adaptive_sampling", True)),
                        "adaptive_threshold": float(render_settings.get("adaptive_threshold", 0.05)),
                        "samples": int(render_settings.get("samples", 128)),
                        "use_denoising": bool(render_settings.get("use_denoising", True)),
                        "denoiser": render_settings.get("denoiser", "AUTO"),
                        "resolution_percentage": int(render_settings.get("resolution_percentage", 100)),
                        "output_format": render_settings.get("output_format", "keep"),
                        "pause_flag_path": str(pause_flag),
                        "stop_flag_path": str(stop_flag),
                    }
                    job_file.write_text(json.dumps(job_payload, ensure_ascii=False, indent=2), encoding="utf-8")
                except Exception as prep_exc:
                    err_text = f"Ошибка подготовки сцены: {prep_exc}"
                    failed_scenes.append(
                        {"scene": scene_name, "error": err_text, "elapsed": round(time.time() - scene_t0, 1)}
                    )
                    self._on_event(
                        "scene_progress",
                        {
                            "scene": scene_name,
                            "status": "error",
                            "error": err_text,
                            "scene_index": idx,
                            "total_scenes": len(scenes),
                            "done_frames": 0,
                            "total_frames": 0,
                        },
                    )
                    continue

                with self._lock:
                    self._current_is_video = False
                    self._status.update(
                        {
                            "current_scene": scene_name,
                            "current_output_dir": str(out_dir),
                            "last_frame_time": None,
                            "scene_index": idx,
                            "total_scenes": len(scenes),
                            "current_frame": frame_start,
                            "done_frames": 0,
                            "total_frames": total_frames,
                            "sample_progress": "",
                            "remaining": "",
                        }
                    )

                self._on_event(
                    "scene_progress",
                    {
                        "scene": scene_name,
                        "status": "rendering",
                        "scene_index": idx,
                        "total_scenes": len(scenes),
                        "current_frame": frame_start,
                        "done_frames": 0,
                        "total_frames": total_frames,
                        "output_dir": str(out_dir),
                    },
                )

                cmd = [
                    blender_path,
                    "-b",
                    blend_path,
                    "--python-exit-code",
                    "1",
                    "--python",
                    str(RENDER_SCRIPT),
                    "--",
                    str(job_file),
                ]

                scene_t0 = time.time()
                scene_error = ""
                scene_done_frames = 0
                last_frame_time: float | None = None
                last_log_lines: list[str] = []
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
                        env=_blender_env(),
                        creationflags=no_window_flags(),
                    )
                    assign_proc_to_job(self._job_handle, proc.pid)
                    with self._lock:
                        if self._stop_requested:
                            abort_now = True
                        else:
                            self._proc = proc
                            abort_now = False
                    if abort_now:
                        try:
                            proc.terminate()
                        except Exception:
                            pass
                        stopped = True
                        ret = -1
                    else:
                        assert proc.stdout is not None
                        for raw_line in proc.stdout:
                            line = raw_line.strip()
                            if not line:
                                continue
                            if line.startswith("@@RQ@@"):
                                try:
                                    ev = json.loads(line[6:])
                                except Exception:
                                    continue
                                etype = ev.get("event")
                                if etype == "scene_start":
                                    fmt = str(ev.get("file_format") or "")
                                    mtype = str(ev.get("media_type") or "")
                                    is_vid = fmt in _VIDEO_FILE_FORMATS or mtype == "VIDEO"
                                    cleared_pause = False
                                    with self._lock:
                                        self._current_is_video = is_vid
                                        if is_vid and (self._pause_requested or self._paused):
                                            self._pause_requested = False
                                            self._paused = False
                                            self._status["pause_requested"] = False
                                            self._status["paused"] = False
                                            cleared_pause = True
                                    if cleared_pause:
                                        try:
                                            if pause_flag.exists():
                                                pause_flag.unlink()
                                        except Exception:
                                            pass
                                        self._on_event(
                                            "render_pause_changed",
                                            {"paused": False, "pause_requested": False},
                                        )
                                elif etype == "frame_start":
                                    with self._lock:
                                        self._status["current_frame"] = int(ev.get("frame", frame_start))
                                        self._status["sample_progress"] = ""
                                        self._status["remaining"] = ""
                                    self._on_event(
                                        "scene_progress",
                                        {
                                            "scene": scene_name,
                                            "status": "rendering",
                                            "scene_index": idx,
                                            "total_scenes": len(scenes),
                                            "current_frame": int(ev.get("frame", frame_start)),
                                            "done_frames": scene_done_frames,
                                            "total_frames": total_frames,
                                            "frame_event": "start",
                                            "last_frame_time": last_frame_time,
                                        },
                                    )
                                elif etype == "frame_done":
                                    scene_done_frames = int(ev.get("index", scene_done_frames + 1))
                                    if ev.get("frame_time") is not None:
                                        last_frame_time = float(ev["frame_time"])
                                    with self._lock:
                                        self._status["done_frames"] = scene_done_frames
                                        self._status["current_frame"] = int(ev.get("frame", frame_start))
                                        self._status["sample_progress"] = ""
                                        self._status["remaining"] = ""
                                        if last_frame_time is not None:
                                            self._status["last_frame_time"] = last_frame_time
                                    self._on_event(
                                        "scene_progress",
                                        {
                                            "scene": scene_name,
                                            "status": "rendering",
                                            "scene_index": idx,
                                            "total_scenes": len(scenes),
                                            "current_frame": int(ev.get("frame", frame_start)),
                                            "done_frames": scene_done_frames,
                                            "total_frames": total_frames,
                                            "frame_event": "done",
                                            "last_frame_time": last_frame_time,
                                        },
                                    )
                                elif etype == "paused":
                                    with self._lock:
                                        self._paused = True
                                        self._pause_requested = True
                                        self._status["paused"] = True
                                        self._status["pause_requested"] = True
                                    self._on_event(
                                        "render_pause_changed",
                                        {"paused": True, "pause_requested": True},
                                    )
                                    self._on_event(
                                        "render_log",
                                        {"line": f"[{scene_name}] Пауза перед кадром {ev.get('next_frame')}"},
                                    )
                                elif etype == "resumed":
                                    with self._lock:
                                        self._paused = False
                                        self._pause_requested = False
                                        self._status["paused"] = False
                                        self._status["pause_requested"] = False
                                    self._on_event(
                                        "render_pause_changed",
                                        {"paused": False, "pause_requested": False},
                                    )
                                    self._on_event(
                                        "render_log",
                                        {"line": f"[{scene_name}] Продолжение с кадра {ev.get('frame')}"},
                                    )
                                elif etype == "error":
                                    scene_error = str(ev.get("message") or "Ошибка рендера сцены")
                                    self._on_event("render_log", {"line": f"[Ошибка] {scene_error}"})
                                elif etype == "stopped":
                                    stopped = True
                            else:
                                last_log_lines.append(line)
                                if len(last_log_lines) > 20:
                                    last_log_lines.pop(0)

                                saved_m = _SAVED_RE.search(line)
                                if saved_m:
                                    saved_candidate = saved_m.group(1).strip()
                                    if saved_candidate:
                                        with self._lock:
                                            self._status["last_saved_file"] = saved_candidate
                                        invalidate_preview_cache()

                                time_m = _TIME_RE.search(line)
                                append_m = _APPEND_FRAME_RE.search(line)
                                if time_m and (
                                    "Saving" in line
                                    or "Finished" in line
                                    or "Saved:" in line
                                    or append_m is not None
                                ):
                                    last_frame_time = _parse_time_match(time_m)
                                    with self._lock:
                                        self._status["last_frame_time"] = last_frame_time

                                if any(
                                    stage in line
                                    for stage in ("Finished", "Denoising", "Compositing", "Saving")
                                ):
                                    with self._lock:
                                        self._status["sample_progress"] = ""
                                        self._status["remaining"] = ""

                                if append_m:
                                    app_frame = int(append_m.group(1))
                                    scene_done_frames = min(total_frames, scene_done_frames + 1)
                                    with self._lock:
                                        self._status["done_frames"] = scene_done_frames
                                        self._status["current_frame"] = app_frame
                                    self._on_event(
                                        "scene_progress",
                                        {
                                            "scene": scene_name,
                                            "status": "rendering",
                                            "scene_index": idx,
                                            "total_scenes": len(scenes),
                                            "current_frame": app_frame,
                                            "done_frames": scene_done_frames,
                                            "total_frames": total_frames,
                                            "frame_event": "done",
                                            "last_frame_time": last_frame_time,
                                        },
                                    )

                                sample_m = _SAMPLE_RE.search(line)
                                frame_m = _FRAME_RE.search(line)
                                rem_m = _REMAINING_RE.search(line)
                                if sample_m or frame_m:
                                    sample_txt = f"{sample_m.group(1)}/{sample_m.group(2)}" if sample_m else ""
                                    rem_txt = rem_m.group(1) if rem_m else ""
                                    with self._lock:
                                        cur_f = int(frame_m.group(1)) if frame_m else self._status["current_frame"]
                                        self._status["current_frame"] = cur_f
                                        if sample_txt:
                                            self._status["sample_progress"] = sample_txt
                                        if rem_txt:
                                            self._status["remaining"] = rem_txt
                                    self._on_event(
                                        "render_sample",
                                        {
                                            "scene": scene_name,
                                            "frame": cur_f,
                                            "sample": sample_txt,
                                            "remaining": rem_txt,
                                            "last_frame_time": last_frame_time,
                                        },
                                    )

                                # Avoid flooding the log with per-sample Cycles progress lines
                                is_log_worthy = any(
                                    kw in line
                                    for kw in ("Saved:", "Append frame", "Error", "Traceback", "Finished", "Warning:")
                                )
                                if is_log_worthy and not sample_m:
                                    self._on_event("render_log", {"line": line})

                        ret = proc.wait()
                except Exception as exc:
                    ret = -1
                    scene_error = str(exc)
                finally:
                    with self._lock:
                        if self._proc is proc:
                            self._proc = None
                        self._current_is_video = False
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

                scene_elapsed = time.time() - scene_t0

                if self._stop_requested or stopped:
                    stopped = True
                    if scene_done_frames > 0:
                        partial_stopped_frames += scene_done_frames
                        partial_stopped_elapsed += scene_elapsed
                    self._on_event(
                        "scene_progress",
                        {
                            "scene": scene_name,
                            "status": "stopped",
                            "scene_index": idx,
                            "total_scenes": len(scenes),
                            "done_frames": scene_done_frames,
                            "total_frames": total_frames,
                        },
                    )
                    break

                if ret == 0 and not scene_error:
                    info = {
                        "scene": scene_name,
                        "output_dir": str(out_dir),
                        "frames": total_frames,
                        "elapsed": round(scene_elapsed, 1),
                    }
                    completed_scenes.append(info)
                    invalidate_preview_cache()
                    self._on_event(
                        "scene_progress",
                        {
                            "scene": scene_name,
                            "status": "done",
                            "scene_index": idx,
                            "total_scenes": len(scenes),
                            "done_frames": total_frames,
                            "total_frames": total_frames,
                            "elapsed": round(scene_elapsed, 1),
                        },
                    )
                    if on_scene_done:
                        try:
                            on_scene_done(info)
                        except Exception:
                            pass
                else:
                    err_text = scene_error or _extract_meaningful_error(last_log_lines, ret)
                    if scene_done_frames > 0:
                        partial_stopped_frames += scene_done_frames
                        partial_stopped_elapsed += scene_elapsed
                    fail_info = {
                        "scene": scene_name,
                        "error": err_text,
                        "elapsed": round(scene_elapsed, 1),
                    }
                    failed_scenes.append(fail_info)
                    self._on_event(
                        "scene_progress",
                        {
                            "scene": scene_name,
                            "status": "error",
                            "error": err_text,
                            "scene_index": idx,
                            "total_scenes": len(scenes),
                            "done_frames": scene_done_frames,
                            "total_frames": total_frames,
                        },
                    )
        finally:
            for _ in range(3):
                try:
                    shutil.rmtree(run_tmp)
                    break
                except Exception:
                    time.sleep(0.15)
            else:
                shutil.rmtree(run_tmp, ignore_errors=True)

            total_elapsed = round(time.time() - started_at, 1)
            summary = {
                "blend_path": blend_path,
                "blend_name": Path(blend_path).name,
                "completed": completed_scenes,
                "failed": failed_scenes,
                "stopped": stopped,
                "total_elapsed": total_elapsed,
                "stopped_frames": partial_stopped_frames,
                "stopped_elapsed": round(partial_stopped_elapsed, 1),
            }

            with self._lock:
                self._running = False
                self._paused = False
                self._pause_requested = False
                self._current_is_video = False
                self._pause_flag = None
                self._stop_flag = None
                self._status["running"] = False
                self._status["paused"] = False
                self._status["pause_requested"] = False

            invalidate_preview_cache()
            self._on_event("queue_finished", summary)
            if on_queue_done:
                try:
                    on_queue_done(summary)
                except Exception:
                    pass
