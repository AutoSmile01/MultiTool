from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Callable

from .config import DATA_DIR, sanitize_filename

SCRIPTS_DIR = Path(__file__).resolve().parent / "blender_scripts"
INSPECT_SCRIPT = SCRIPTS_DIR / "inspect_blend.py"
RENDER_SCRIPT = SCRIPTS_DIR / "render_scene.py"

_SAMPLE_RE = re.compile(r"Sample\s+(\d+)/(\d+)", re.IGNORECASE)
_FRAME_RE = re.compile(r"Fra:(\d+)")
_REMAINING_RE = re.compile(r"Remaining:([0-9:.]+)")
_TIME_RE = re.compile(r"Time:(\d+):(\d+(?:\.\d+)?)")


def _no_window_flags() -> int:
    if os.name == "nt":
        return getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    return 0


def inspect_blend_file(blender_path: str, blend_path: str, timeout: int = 90) -> dict[str, Any]:
    """Run Blender in background mode to read scenes and render settings from a .blend file."""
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
            str(blend),
            "--python-exit-code",
            "1",
            "--python",
            str(INSPECT_SCRIPT),
            "--",
            str(out_json),
        ]
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                creationflags=_no_window_flags(),
            )
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": "Blender слишком долго открывал проект (таймаут 90 сек)."}
        except Exception as exc:
            return {"ok": False, "error": f"Ошибка запуска Blender: {exc}"}

        if out_json.is_file():
            try:
                data = json.loads(out_json.read_text(encoding="utf-8"))
                if isinstance(data, dict) and data.get("ok"):
                    return data
            except Exception as exc:
                return {"ok": False, "error": f"Ошибка чтения данных проекта: {exc}"}

        raw_lines = [
            ln.strip()
            for ln in (proc.stderr or proc.stdout or "").splitlines()
            if ln.strip() and not ln.strip().startswith("TBBmalloc:")
        ]
        err_tail = raw_lines[-8:]
        err_msg = "\n".join(err_tail) if err_tail else f"Код возврата Blender: {proc.returncode}"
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
        self._running = False
        self._paused = False
        self._stop_requested = False
        self._pause_flag: Path | None = None
        self._stop_flag: Path | None = None
        self._status: dict[str, Any] = {
            "running": False,
            "paused": False,
            "current_scene": None,
            "scene_index": 0,
            "total_scenes": 0,
            "current_frame": 0,
            "done_frames": 0,
            "total_frames": 0,
            "sample_progress": "",
            "remaining": "",
            "started_at": 0.0,
        }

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
            self._stop_requested = False
            self._status = {
                "running": True,
                "paused": False,
                "current_scene": scenes[0]["name"],
                "scene_index": 0,
                "total_scenes": len(scenes),
                "current_frame": 0,
                "done_frames": 0,
                "total_frames": 0,
                "sample_progress": "",
                "remaining": "",
                "started_at": time.time(),
            }

        self._thread = threading.Thread(
            target=self._run_worker,
            args=(blender_path, blend_path, scenes, render_settings, on_scene_done, on_queue_done),
            daemon=True,
        )
        self._thread.start()
        return {"ok": True}

    def toggle_pause(self) -> dict[str, Any]:
        with self._lock:
            if not self._running:
                return {"ok": False, "paused": False}
            self._paused = not self._paused
            self._status["paused"] = self._paused
            paused = self._paused
            flag = self._pause_flag

        if flag is not None:
            try:
                if paused:
                    flag.write_text("1", encoding="utf-8")
                elif flag.exists():
                    flag.unlink()
            except Exception:
                pass

        self._on_event("render_pause_changed", {"paused": paused})
        return {"ok": True, "paused": paused}

    def stop(self) -> dict[str, Any]:
        with self._lock:
            if not self._running:
                return {"ok": True}
            self._stop_requested = True
            self._paused = False
            self._status["paused"] = False
            stop_flag = self._stop_flag
            pause_flag = self._pause_flag
            proc = self._proc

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
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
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

        run_tmp = Path(tempfile.mkdtemp(prefix="rq_run_", dir=str(DATA_DIR)))
        pause_flag = run_tmp / "pause.flag"
        stop_flag = run_tmp / "stop.flag"

        with self._lock:
            self._pause_flag = pause_flag
            self._stop_flag = stop_flag

        try:
            for idx, sc in enumerate(scenes, start=1):
                # Wait if paused between scenes
                while True:
                    with self._lock:
                        is_stop = self._stop_requested
                        is_pause = self._paused
                    if is_stop:
                        stopped = True
                        break
                    if not is_pause:
                        break
                    time.sleep(0.25)

                if stopped:
                    break

                scene_name = str(sc["name"])
                out_dir = Path(str(sc["output_dir"]))
                out_dir.mkdir(parents=True, exist_ok=True)

                frame_start = int(sc.get("frame_start", 1))
                frame_end = int(sc.get("frame_end", frame_start))
                frame_step = max(1, int(sc.get("frame_step", 1)))
                total_frames = max(1, len(range(frame_start, frame_end + 1, frame_step)))

                with self._lock:
                    self._status.update(
                        {
                            "current_scene": scene_name,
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

                job_file = run_tmp / f"job_{idx}.json"
                job_payload = {
                    "scene_name": scene_name,
                    "frame_start": frame_start,
                    "frame_end": frame_end,
                    "frame_step": frame_step,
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

                try:
                    proc = subprocess.Popen(
                        cmd,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        bufsize=1,
                        creationflags=_no_window_flags(),
                    )
                    with self._lock:
                        self._proc = proc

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
                            if etype == "frame_start":
                                with self._lock:
                                    self._status["current_frame"] = int(ev.get("frame", frame_start))
                                    self._status["sample_progress"] = ""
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
                                self._on_event(
                                    "render_log",
                                    {"line": f"[{scene_name}] Пауза перед кадром {ev.get('next_frame')}"},
                                )
                            elif etype == "resumed":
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
                            if len(last_log_lines) > 12:
                                last_log_lines.pop(0)

                            sample_m = _SAMPLE_RE.search(line)
                            frame_m = _FRAME_RE.search(line)
                            rem_m = _REMAINING_RE.search(line)
                            time_m = _TIME_RE.search(line)
                            if time_m and ("Saving" in line or "Finished" in line or "Saved:" in line):
                                last_frame_time = round(int(time_m.group(1)) * 60 + float(time_m.group(2)), 2)
                            if sample_m or frame_m:
                                sample_txt = f"{sample_m.group(1)}/{sample_m.group(2)}" if sample_m else ""
                                rem_txt = rem_m.group(1) if rem_m else ""
                                cur_f = int(frame_m.group(1)) if frame_m else self._status["current_frame"]
                                with self._lock:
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
                            if any(
                                kw in line
                                for kw in ("Saved:", "Append frame", "Error", "Traceback", "Finished", "Time:")
                            ):
                                self._on_event("render_log", {"line": line})

                    ret = proc.wait()
                except Exception as exc:
                    ret = -1
                    scene_error = str(exc)
                finally:
                    with self._lock:
                        self._proc = None

                scene_elapsed = time.time() - scene_t0

                if self._stop_requested or stopped:
                    stopped = True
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
                    err_text = scene_error or (
                        last_log_lines[-1] if last_log_lines else f"Blender завершился с кодом {ret}"
                    )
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
                        },
                    )
        finally:
            try:
                for p in run_tmp.iterdir():
                    p.unlink(missing_ok=True)
                run_tmp.rmdir()
            except Exception:
                pass

            total_elapsed = round(time.time() - started_at, 1)
            with self._lock:
                self._running = False
                self._paused = False
                self._pause_flag = None
                self._stop_flag = None
                self._status["running"] = False
                self._status["paused"] = False

            summary = {
                "blend_path": blend_path,
                "blend_name": Path(blend_path).name,
                "completed": completed_scenes,
                "failed": failed_scenes,
                "stopped": stopped,
                "total_elapsed": total_elapsed,
            }
            self._on_event("queue_finished", summary)
            if on_queue_done:
                try:
                    on_queue_done(summary)
                except Exception:
                    pass
