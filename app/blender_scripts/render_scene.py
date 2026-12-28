"""Render a single Blender scene animation with quality overrides and pause/stop support."""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import bpy

VIDEO_FORMATS = {"FFMPEG", "AVI_JPEG", "AVI_RAW"}


def _emit(event: str, **data) -> None:
    payload = {"event": event, **data}
    print(f"@@RQ@@{json.dumps(payload, ensure_ascii=True)}", flush=True)


def _get_job_path() -> Path:
    if "--" in sys.argv:
        idx = sys.argv.index("--")
        if idx + 1 < len(sys.argv):
            return Path(sys.argv[idx + 1])
    raise RuntimeError("Missing job JSON path after '--'")


def _resolve_eevee_engine() -> str:
    try:
        items = bpy.types.RenderSettings.bl_rna.properties["engine"].enum_items
        if "BLENDER_EEVEE_NEXT" in items:
            return "BLENDER_EEVEE_NEXT"
    except Exception:
        pass
    return "BLENDER_EEVEE"


def _apply_render_overrides(scene: bpy.types.Scene, job: dict) -> None:
    if not job.get("override_render_settings", True):
        return

    render = scene.render
    cycles = getattr(scene, "cycles", None)
    eevee = getattr(scene, "eevee", None)

    req_engine = str(job.get("render_engine") or "keep")
    if req_engine == "CYCLES":
        render.engine = "CYCLES"
    elif req_engine == "EEVEE":
        render.engine = _resolve_eevee_engine()

    res_pct = job.get("resolution_percentage")
    if res_pct is not None:
        render.resolution_percentage = max(10, min(400, int(res_pct)))

    samples = job.get("samples")
    if render.engine == "CYCLES" and cycles is not None:
        req_device = str(job.get("cycles_device") or "keep")
        if req_device in ("GPU", "CPU"):
            try:
                cycles.device = req_device
            except Exception:
                pass
        if samples is not None:
            try:
                cycles.samples = max(1, int(samples))
            except Exception:
                pass
        if "use_adaptive_sampling" in job:
            try:
                cycles.use_adaptive_sampling = bool(job["use_adaptive_sampling"])
            except Exception:
                pass
        if "adaptive_threshold" in job:
            try:
                cycles.adaptive_threshold = max(0.0001, min(1.0, float(job["adaptive_threshold"])))
            except Exception:
                pass
        if "use_denoising" in job:
            try:
                cycles.use_denoising = bool(job["use_denoising"])
            except Exception:
                pass
        req_denoiser = str(job.get("denoiser") or "AUTO")
        if req_denoiser in ("OPENIMAGEDENOISE", "OPTIX") and hasattr(cycles, "denoiser"):
            try:
                cycles.denoiser = req_denoiser
            except Exception:
                pass
    elif eevee is not None and samples is not None:
        try:
            eevee.taa_render_samples = max(1, int(samples))
        except Exception:
            pass

    req_fmt = str(job.get("output_format") or "keep")
    if req_fmt == "FFMPEG_MP4":
        if hasattr(render.image_settings, "media_type"):
            try:
                render.image_settings.media_type = "VIDEO"
            except Exception:
                pass
        try:
            render.image_settings.file_format = "FFMPEG"
        except Exception:
            pass
        try:
            render.ffmpeg.format = "MPEG4"
            render.ffmpeg.codec = "H264"
            render.ffmpeg.constant_rate_factor = "HIGH"
        except Exception:
            pass
    elif req_fmt in ("PNG", "JPEG", "OPEN_EXR"):
        if hasattr(render.image_settings, "media_type"):
            try:
                render.image_settings.media_type = "IMAGE"
            except Exception:
                pass
        try:
            render.image_settings.file_format = req_fmt
        except Exception:
            pass


def main() -> None:
    job = json.loads(_get_job_path().read_text(encoding="utf-8"))
    scene_name = job["scene_name"]
    if scene_name not in bpy.data.scenes:
        _emit("error", message=f"Сцена '{scene_name}' не найдена в проекте")
        sys.exit(2)

    scene = bpy.data.scenes[scene_name]
    try:
        if getattr(bpy.context, "window", None) is not None:
            bpy.context.window.scene = scene
    except Exception:
        pass

    if scene.camera is None:
        _emit("error", message=f"В сцене '{scene_name}' не назначена активная камера")
        sys.exit(3)

    frame_start = int(job.get("frame_start", scene.frame_start))
    frame_end = int(job.get("frame_end", scene.frame_end))
    frame_step = max(1, int(job.get("frame_step", scene.frame_step)))
    if frame_end < frame_start:
        frame_end = frame_start

    scene.frame_start = frame_start
    scene.frame_end = frame_end
    scene.frame_step = frame_step

    _apply_render_overrides(scene, job)

    output_dir = Path(job["output_dir"])
    output_dir.mkdir(parents=True, exist_ok=True)
    file_prefix = str(job.get("file_prefix") or "")
    scene.render.use_file_extension = True

    pause_flag = Path(job["pause_flag_path"]) if job.get("pause_flag_path") else None
    stop_flag = Path(job["stop_flag_path"]) if job.get("stop_flag_path") else None

    file_format = str(scene.render.image_settings.file_format)
    media_type = str(getattr(scene.render.image_settings, "media_type", "") or "")
    raw_frames_list = job.get("frames_list")
    if isinstance(raw_frames_list, list) and raw_frames_list:
        frames: list[int] | range = sorted(set(int(f) for f in raw_frames_list))
        custom_frames_mode = True
    else:
        frames = range(frame_start, frame_end + 1, frame_step)
        custom_frames_mode = False
    total_frames = len(frames)
    if total_frames > 500_000:
        _emit(
            "error",
            message=f"Слишком большой диапазон кадров ({total_frames}). Проверь Start/End/Step.",
        )
        sys.exit(6)

    _emit(
        "scene_start",
        scene=scene_name,
        engine=scene.render.engine,
        file_format=file_format,
        media_type=media_type,
        total_frames=total_frames,
        frame_start=frames[0] if total_frames else frame_start,
        frame_end=frames[-1] if total_frames else frame_end,
        output_dir=str(output_dir),
        custom_frames=custom_frames_mode,
    )

    def _run_render_op(**kwargs) -> None:
        try:
            if hasattr(bpy.context, "temp_override"):
                with bpy.context.temp_override(scene=scene):
                    res = bpy.ops.render.render(**kwargs)
            else:
                res = bpy.ops.render.render(**kwargs)
        except Exception as exc:
            _emit("error", message=f"Ошибка рендера Blender: {exc}")
            sys.exit(4)
        if not (isinstance(res, (set, list, tuple)) and "FINISHED" in res):
            if stop_flag and stop_flag.exists():
                return
            _emit("error", message=f"Рендер Blender не завершился корректно (статус: {res})")
            sys.exit(4)

    if file_format in VIDEO_FORMATS or media_type == "VIDEO":
        if custom_frames_mode:
            _emit(
                "error",
                message="Дорендер отдельных кадров поддерживается только для секвенций изображений (PNG, JPEG, OpenEXR), а не для видеофайла.",
            )
            sys.exit(5)
        if stop_flag and stop_flag.exists():
            _emit("stopped", scene=scene_name, rendered_frames=0)
            return
        base_name = file_prefix.rstrip("_") or scene_name
        scene.render.filepath = str(output_dir / f"{base_name}_")
        _run_render_op(animation=True, scene=scene.name)
        _emit("scene_done", scene=scene_name, rendered_frames=total_frames)
        return

    # Image sequence: frame-by-frame loop enables clean pause/resume between frames
    rendered = 0
    was_paused = False
    for idx, frame in enumerate(frames, start=1):
        while pause_flag and pause_flag.exists():
            if stop_flag and stop_flag.exists():
                _emit("stopped", scene=scene_name, rendered_frames=rendered)
                return
            if not was_paused:
                was_paused = True
                _emit("paused", scene=scene_name, next_frame=frame, done_frames=rendered, total_frames=total_frames)
            time.sleep(0.35)

        if was_paused:
            was_paused = False
            _emit("resumed", scene=scene_name, frame=frame)

        if stop_flag and stop_flag.exists():
            _emit("stopped", scene=scene_name, rendered_frames=rendered)
            return

        scene.frame_set(frame)
        frame_name = f"{file_prefix}{frame:04d}"
        scene.render.filepath = str(output_dir / frame_name)
        frame_t0 = time.perf_counter()
        _emit("frame_start", scene=scene_name, frame=frame, index=idx, total_frames=total_frames)
        _run_render_op(write_still=True, scene=scene.name)
        frame_elapsed = round(time.perf_counter() - frame_t0, 2)
        rendered += 1
        _emit(
            "frame_done",
            scene=scene_name,
            frame=frame,
            index=idx,
            total_frames=total_frames,
            frame_time=frame_elapsed,
        )

    _emit("scene_done", scene=scene_name, rendered_frames=rendered)


if __name__ == "__main__":
    main()
