"""Isolated worker subprocess for Neural Render AI Filter (RealVisXL V5.0 Lightning + SDXL Tile ControlNet).

Runs in a separate Python process so PyTorch CUDA 13 DLLs never collide with
MultiTool's CUDA 12 DLLs and VRAM is 100% reclaimed on worker exit.
"""
from __future__ import annotations

import gc
import json
import math
import sys
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image, ImageFilter

Image.MAX_IMAGE_PIXELS = 300_000_000

_PROTO_OUT = sys.stdout

STYLE_PROMPTS: dict[str, tuple[str, str]] = {
    "photoreal": (
        "photorealistic, ultra detailed natural textures, physically based materials, "
        "realistic lighting and reflections, crisp micro-details, raw photo, sharp focus",
        "cartoon, anime, plastic, lowres, blurry, noise, artifacts, deformed, oversaturated, flat lighting",
    ),
    "cinematic": (
        "cinematic film still, dramatic realistic lighting, rich physically based materials, "
        "subtle depth and atmosphere, ultra detailed textures, 35mm movie frame, sharp optics",
        "flat lighting, plastic, cartoon, anime, lowres, blurry, oversaturated, cheap cgi, deformed",
    ),
    "clean_photo": (
        "natural DSLR photograph, true to life textures, realistic skin and fabric, "
        "clean optical sharpness, balanced natural lighting and colors",
        "artificial, overprocessed, plastic skin, hdr halos, cartoon, blurry, noise, jpeg artifacts",
    ),
}


def _emit(obj: dict[str, Any]) -> None:
    _PROTO_OUT.write(json.dumps(obj, ensure_ascii=True) + "\n")
    _PROTO_OUT.flush()


def _round8(val: int, minimum: int = 8) -> int:
    return max(minimum, int(round(val / 8.0)) * 8)


def _wavelet_color_match(generated: Image.Image, reference: Image.Image, strength: float = 0.45) -> Image.Image:
    """Transfer low-frequency color/exposure from reference while keeping high-frequency generated detail."""
    alpha = max(0.0, min(1.0, float(strength)))
    if alpha <= 0.01:
        return generated
    if reference.size != generated.size:
        reference = reference.resize(generated.size, Image.Resampling.LANCZOS)
    radius = max(12, min(48, min(generated.size) // 24))
    gen_low = np.asarray(generated.filter(ImageFilter.GaussianBlur(radius=radius)), dtype=np.float32)
    ref_low = np.asarray(reference.filter(ImageFilter.GaussianBlur(radius=radius)), dtype=np.float32)
    gen_arr = np.asarray(generated, dtype=np.float32)
    matched = np.clip(gen_arr + (ref_low - gen_low) * alpha, 0.0, 255.0).astype(np.uint8)
    return Image.fromarray(matched, mode="RGB")


def _make_weight_mask(h: int, w: int, pt: int, pb: int, pl: int, pr: int) -> np.ndarray:
    wy = np.ones((h,), dtype=np.float32)
    wx = np.ones((w,), dtype=np.float32)
    if pt > 0:
        n = min(pt, h)
        wy[:n] = np.minimum(wy[:n], np.linspace(0.01, 1.0, n, dtype=np.float32))
    if pb > 0:
        n = min(pb, h)
        wy[h - n :] = np.minimum(wy[h - n :], np.linspace(1.0, 0.01, n, dtype=np.float32))
    if pl > 0:
        n = min(pl, w)
        wx[:n] = np.minimum(wx[:n], np.linspace(0.01, 1.0, n, dtype=np.float32))
    if pr > 0:
        n = min(pr, w)
        wx[w - n :] = np.minimum(wx[w - n :], np.linspace(1.0, 0.01, n, dtype=np.float32))
    return (wy[:, None] * wx[None, :])[:, :, None]


def _axis_starts(length: int, tile_len: int, overlap: int) -> list[int]:
    if length <= tile_len:
        return [0]
    step = max(64, tile_len - overlap)
    starts: list[int] = []
    pos = 0
    while True:
        if pos + tile_len >= length:
            starts.append(max(0, length - tile_len))
            break
        starts.append(pos)
        pos += step
    return list(dict.fromkeys(starts))


def main() -> None:
    global _PROTO_OUT
    for stream in (sys.stdin, sys.stdout):
        reconf = getattr(stream, "reconfigure", None)
        if callable(reconf):
            try:
                reconf(encoding="utf-8")
            except Exception:
                pass
    # Isolate JSON-lines protocol channel from noisy library stdout prints
    _PROTO_OUT = sys.stdout
    sys.stdout = sys.stderr

    try:
        import torch
        from diffusers import (
            AutoencoderKL,
            ControlNetModel,
            DPMSolverMultistepScheduler,
            StableDiffusionXLControlNetImg2ImgPipeline,
        )
    except Exception as exc:
        _emit({"event": "done", "ok": False, "error": f"Ошибка импорта SDXL: {exc}"})
        return

    pipe: Any = None
    pipe_key: tuple[str, str, str, str] | None = None

    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except Exception as exc:
            _emit({"event": "done", "ok": False, "error": f"Invalid JSON: {exc}"})
            continue

        cmd = str(req.get("cmd") or "").strip().lower()
        if cmd == "quit":
            break
        if cmd == "ping":
            _emit({"event": "pong", "ok": True})
            continue
        if cmd != "enhance":
            _emit({"event": "done", "ok": False, "error": f"Unknown command: {cmd}"})
            continue

        try:
            base_dir = str(req["base_dir"])
            cn_dir = str(req["controlnet_dir"])
            vae_dir = str(req["vae_dir"])
            req_dev = str(req.get("device") or "auto").strip().lower()
            use_cuda = req_dev != "cpu" and torch.cuda.is_available()
            resolved_dev = "cuda" if use_cuda else "cpu"
            dtype = torch.float16 if use_cuda else torch.float32
            provider_label = "CUDAExecutionProvider" if use_cuda else "CPUExecutionProvider"

            key = (base_dir, cn_dir, vae_dir, resolved_dev)
            if pipe is None or pipe_key != key:
                pipe = None
                gc.collect()
                if torch.cuda.is_available():
                    torch.cuda.empty_cache()

                controlnet = ControlNetModel.from_pretrained(
                    cn_dir,
                    torch_dtype=dtype,
                    use_safetensors=True,
                    local_files_only=True,
                )
                vae = AutoencoderKL.from_pretrained(
                    vae_dir,
                    torch_dtype=dtype,
                    use_safetensors=True,
                    local_files_only=True,
                )
                # Always load fp16 safetensors (the only files downloaded locally) and cast to target dtype
                pipe = StableDiffusionXLControlNetImg2ImgPipeline.from_pretrained(
                    base_dir,
                    controlnet=controlnet,
                    vae=vae,
                    torch_dtype=dtype,
                    variant="fp16",
                    use_safetensors=True,
                    local_files_only=True,
                )
                pipe.scheduler = DPMSolverMultistepScheduler.from_config(
                    pipe.scheduler.config,
                    algorithm_type="sde-dpmsolver++",
                    use_karras_sigmas=True,
                )
                pipe.set_progress_bar_config(disable=True)
                if use_cuda:
                    pipe.enable_model_cpu_offload()
                    if hasattr(pipe.vae, "enable_tiling"):
                        pipe.vae.enable_tiling()
                    if hasattr(pipe.vae, "enable_slicing"):
                        pipe.vae.enable_slicing()
                else:
                    pipe.to("cpu")
                pipe_key = key

            src_path = Path(req["src_path"])
            dst_path = Path(req["dst_path"])
            style_key = str(req.get("style") or "photoreal").strip().lower()
            base_prompt, neg_prompt = STYLE_PROMPTS.get(style_key, STYLE_PROMPTS["photoreal"])
            extra_prompt = str(req.get("prompt") or "").strip()
            prompt = f"{extra_prompt}, {base_prompt}" if extra_prompt else base_prompt

            strength = max(0.15, min(0.85, float(req.get("strength", 0.42))))
            cn_scale = max(0.25, min(1.0, float(req.get("controlnet_scale", 0.78))))
            steps = max(6, min(30, int(req.get("steps", 12))))
            # Ensure int(steps * strength) >= 2 so sde-dpmsolver++ never gets an empty timesteps tensor
            min_steps = int(math.ceil(2.0 / strength))
            if steps < min_steps:
                steps = min(40, min_steps)
            guidance = max(1.0, min(5.0, float(req.get("guidance_scale", 1.8))))
            color_match = max(0.0, min(1.0, float(req.get("color_match", 0.45))))
            try:
                seed = abs(int(req.get("seed", 42))) % 2147483647
            except (TypeError, ValueError):
                seed = 42
            seamless = bool(req.get("seamless", False))

            with Image.open(src_path) as im:
                rgb_pil = im.convert("RGB")
                rgb_pil.load()

            src_w, src_h = rgb_pil.size
            work_pil = rgb_pil
            wrap_pad = 0
            if seamless and src_h > 64 and src_w > 64:
                wrap_pad = max(32, min(96, src_h // 6, src_w // 6))
                arr = np.asarray(rgb_pil, dtype=np.uint8)
                padded_arr = np.pad(arr, ((wrap_pad, wrap_pad), (wrap_pad, wrap_pad), (0, 0)), mode="wrap")
                work_pil = Image.fromarray(padded_arr, mode="RGB")

            ww, wh = work_pil.size
            # Run full-frame when <= 1408px on longest side (fast, best global lighting consistency).
            # Run feathered overlapping 1024px tiles for larger images (FullHD/2K/4K) to keep crisp native detail.
            max_single = 1408

            def _run_patch(patch_pil: Image.Image, tile_idx: int, total_tiles: int) -> Image.Image:
                pw, ph = patch_pil.size
                # Keep patch within SDXL comfortable size while strictly preserving aspect ratio
                scale = 1.0
                if max(pw, ph) < 768:
                    scale = 1024.0 / max(pw, ph)
                elif max(pw, ph) > max_single:
                    scale = max_single / max(pw, ph)
                rw = _round8(int(round(pw * scale)), 8)
                rh = _round8(int(round(ph * scale)), 8)
                inp = patch_pil.resize((rw, rh), Image.Resampling.LANCZOS) if (rw, rh) != (pw, ph) else patch_pil

                # Pad narrow/panoramic images with edge reflection instead of stretching to 512px
                pad_r = max(0, 512 - rw)
                pad_b = max(0, 512 - rh)
                if pad_r > 0 or pad_b > 0:
                    arr_in = np.asarray(inp, dtype=np.uint8)
                    arr_pad = np.pad(arr_in, ((0, pad_b), (0, pad_r), (0, 0)), mode="edge")
                    inp = Image.fromarray(arr_pad, mode="RGB")

                gen = torch.Generator(device="cpu").manual_seed((seed + tile_idx) % 2147483647)

                def _step_cb(_pipe: Any, step_idx: int, _t: Any, cb_kwargs: dict[str, Any]) -> dict[str, Any]:
                    if total_tiles == 1:
                        eff_steps = max(1, int(steps * strength))
                        _emit({"event": "tile", "done": min(step_idx + 1, eff_steps), "total": eff_steps})
                    return cb_kwargs

                res = pipe(
                    prompt=prompt,
                    negative_prompt=neg_prompt,
                    image=inp,
                    control_image=inp,
                    num_inference_steps=steps,
                    strength=strength,
                    guidance_scale=guidance,
                    controlnet_conditioning_scale=cn_scale,
                    generator=gen,
                    callback_on_step_end=_step_cb if total_tiles == 1 else None,
                ).images[0]
                if pad_r > 0 or pad_b > 0:
                    res = res.crop((0, 0, rw, rh))
                if res.size != (pw, ph):
                    res = res.resize((pw, ph), Image.Resampling.LANCZOS)
                if color_match > 0.01:
                    res = _wavelet_color_match(res, patch_pil, strength=color_match)
                if total_tiles > 1:
                    _emit({"event": "tile", "done": tile_idx + 1, "total": total_tiles})
                return res

            if max(ww, wh) <= max_single:
                out_pil = _run_patch(work_pil, 0, 1)
            else:
                tile_w = min(ww, 1088)
                tile_h = min(wh, 1088)
                ov = 192
                xs = _axis_starts(ww, tile_w, ov)
                ys = _axis_starts(wh, tile_h, ov)
                total_tiles = len(xs) * len(ys)
                acc = np.zeros((wh, ww, 3), dtype=np.float32)
                w_acc = np.zeros((wh, ww, 1), dtype=np.float32)
                t_idx = 0
                for y0 in ys:
                    y1 = min(wh, y0 + tile_h)
                    for x0 in xs:
                        x1 = min(ww, x0 + tile_w)
                        patch = work_pil.crop((x0, y0, x1, y1))
                        enh = _run_patch(patch, t_idx, total_tiles)
                        enh_arr = np.asarray(enh, dtype=np.float32)
                        pt = ov if y0 > 0 else 0
                        pb = ov if y1 < wh else 0
                        pl = ov if x0 > 0 else 0
                        pr = ov if x1 < ww else 0
                        mask = _make_weight_mask(y1 - y0, x1 - x0, pt, pb, pl, pr)
                        acc[y0:y1, x0:x1, :] += enh_arr * mask
                        w_acc[y0:y1, x0:x1, :] += mask
                        t_idx += 1
                blended = np.clip(np.rint(acc / np.maximum(w_acc, 1e-6)), 0, 255).astype(np.uint8)
                out_pil = Image.fromarray(blended, mode="RGB")

            if wrap_pad > 0:
                out_pil = out_pil.crop((wrap_pad, wrap_pad, wrap_pad + src_w, wrap_pad + src_h))
            if out_pil.size != (src_w, src_h):
                out_pil = out_pil.resize((src_w, src_h), Image.Resampling.LANCZOS)

            dst_path.parent.mkdir(parents=True, exist_ok=True)
            out_pil.save(dst_path, format="PNG", compress_level=1)
            _emit(
                {
                    "event": "done",
                    "ok": True,
                    "provider": provider_label,
                    "width": out_pil.size[0],
                    "height": out_pil.size[1],
                }
            )
        except Exception as exc:
            gc.collect()
            try:
                if torch.cuda.is_available():
                    torch.cuda.empty_cache()
            except Exception:
                pass
            _emit({"event": "done", "ok": False, "error": str(exc)})


if __name__ == "__main__":
    main()
