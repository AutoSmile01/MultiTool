"""Inspect a .blend file inside Blender background mode and write scene metadata to JSON."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import bpy


def _get_arg_after_double_dash() -> str:
    if "--" in sys.argv:
        idx = sys.argv.index("--")
        if idx + 1 < len(sys.argv):
            return sys.argv[idx + 1]
    raise RuntimeError("Missing output JSON path argument after '--'")


def _inspect_scene(scene: bpy.types.Scene, active_name: str) -> dict:
    render = scene.render
    img = render.image_settings
    cycles = getattr(scene, "cycles", None)
    eevee = getattr(scene, "eevee", None)

    raw_output = render.filepath or ""
    try:
        abs_output = bpy.path.abspath(raw_output) if raw_output else ""
    except Exception:
        abs_output = raw_output

    # Determine output folder from Blender's filepath
    output_dir = ""
    if abs_output:
        p = Path(abs_output)
        if raw_output.endswith(("/", "\\")) or p.is_dir():
            output_dir = str(p)
        else:
            output_dir = str(p.parent)

    samples = 128
    use_adaptive = True
    adaptive_threshold = 0.01
    use_denoising = True
    denoiser = "OPENIMAGEDENOISE"
    cycles_device = "GPU"

    if render.engine == "CYCLES" and cycles is not None:
        samples = int(getattr(cycles, "samples", 128))
        use_adaptive = bool(getattr(cycles, "use_adaptive_sampling", True))
        adaptive_threshold = float(getattr(cycles, "adaptive_threshold", 0.01))
        use_denoising = bool(getattr(cycles, "use_denoising", True))
        denoiser = str(getattr(cycles, "denoiser", "OPENIMAGEDENOISE"))
        cycles_device = str(getattr(cycles, "device", "GPU"))
    elif render.engine in ("BLENDER_EEVEE", "BLENDER_EEVEE_NEXT") and eevee is not None:
        samples = int(getattr(eevee, "taa_render_samples", 64))
        if cycles is not None:
            use_adaptive = bool(getattr(cycles, "use_adaptive_sampling", True))
            adaptive_threshold = float(getattr(cycles, "adaptive_threshold", 0.01))
            use_denoising = bool(getattr(cycles, "use_denoising", True))
            denoiser = str(getattr(cycles, "denoiser", "OPENIMAGEDENOISE"))
            cycles_device = str(getattr(cycles, "device", "GPU"))

    return {
        "name": scene.name,
        "is_active": scene.name == active_name,
        "engine": render.engine,
        "frame_start": int(scene.frame_start),
        "frame_end": int(scene.frame_end),
        "frame_step": max(1, int(scene.frame_step)),
        "fps": int(render.fps),
        "resolution_x": int(render.resolution_x),
        "resolution_y": int(render.resolution_y),
        "resolution_percentage": int(render.resolution_percentage),
        "file_format": str(img.file_format),
        "raw_output_path": raw_output,
        "output_dir": output_dir,
        "camera": scene.camera.name if scene.camera else None,
        "samples": samples,
        "use_adaptive_sampling": use_adaptive,
        "adaptive_threshold": round(adaptive_threshold, 4),
        "use_denoising": use_denoising,
        "denoiser": denoiser,
        "cycles_device": cycles_device,
    }


def main() -> None:
    out_path = Path(_get_arg_after_double_dash())
    active_scene = bpy.context.scene
    active_name = active_scene.name if active_scene else ""

    scenes = [_inspect_scene(sc, active_name) for sc in bpy.data.scenes]
    payload = {
        "ok": True,
        "blender_version": bpy.app.version_string,
        "blend_path": bpy.data.filepath,
        "active_scene": active_name,
        "scenes": scenes,
    }
    out_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
