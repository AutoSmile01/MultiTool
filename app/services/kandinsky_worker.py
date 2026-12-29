"""Isolated worker subprocess for Kandinsky ImageSR 2.0 (PyTorch CUDA 13 + ConvRot).

Runs in a separate Python process so PyTorch's CUDA 13 DLLs never collide with
MultiTool's CUDA 12 DLLs (ctranslate2 / onnxruntime-gpu) and so VRAM is 100%
reclaimed when the worker exits.
"""
from __future__ import annotations

import gc
import json
import sys
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

Image.MAX_IMAGE_PIXELS = 300_000_000

_PROTO_OUT = sys.stdout


def _emit(obj: dict[str, Any]) -> None:
    _PROTO_OUT.write(json.dumps(obj, ensure_ascii=True) + "\n")
    _PROTO_OUT.flush()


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
        from kandinsky_image_sr.quantization import load_quantized_pipeline
        from kandinsky_image_sr.tiling import tile_positions
    except Exception as exc:
        _emit({"event": "done", "ok": False, "error": f"Ошибка импорта Kandinsky: {exc}"})
        return

    pipe: Any = None
    pipe_key: tuple[str, str, str] | None = None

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
        if cmd != "upscale":
            _emit({"event": "done", "ok": False, "error": f"Unknown command: {cmd}"})
            continue

        try:
            base_dir = str(req["base_dir"])
            weights_path = str(req["weights_path"])
            req_dev = str(req.get("device") or "auto").strip().lower()
            use_cuda = req_dev != "cpu" and torch.cuda.is_available()
            resolved_dev = "cuda" if use_cuda else "cpu"
            provider_label = "CUDAExecutionProvider" if use_cuda else "CPUExecutionProvider"

            key = (base_dir, weights_path, resolved_dev)
            if pipe is None or pipe_key != key:
                pipe = None
                gc.collect()
                if torch.cuda.is_available():
                    torch.cuda.empty_cache()
                pipe = load_quantized_pipeline(
                    base_dir,
                    Path(weights_path),
                    device=resolved_dev,
                    dtype=torch.bfloat16,
                )
                if hasattr(pipe, "enable_acceleration"):
                    pipe.enable_acceleration()
                pipe_key = key

            src_path = Path(req["src_path"])
            dst_path = Path(req["dst_path"])
            sc = int(req.get("upscale_factor") or 4)
            if sc not in (1, 2, 4):
                sc = 4
            creativity = max(0, min(8, int(req.get("creativity") if req.get("creativity") is not None else 4)))
            overlap = max(0.0, min(0.5, float(req.get("overlap") if req.get("overlap") is not None else 0.25)))
            seamless = bool(req.get("seamless", False))

            baked_cfg = getattr(getattr(pipe, "transformer", None), "config", None)
            baked_ls = getattr(baked_cfg, "baked_latent_size", None)
            t_size = int(baked_ls) * 8 if baked_ls is not None else max(256, int(req.get("tile_size") or 1024))
            if t_size % sc != 0:
                t_size = 1024

            with Image.open(src_path) as im:
                rgb_pil = im.convert("RGB")
                rgb_pil.load()

            src_w, src_h = rgb_pil.size
            work_pil = rgb_pil
            wrap_pad = 0
            if seamless and src_h > 1 and src_w > 1:
                wrap_pad = max(16, min(64, src_h // 4, src_w // 4))
                arr = np.asarray(rgb_pil, dtype=np.uint8)
                padded_arr = np.pad(arr, ((wrap_pad, wrap_pad), (wrap_pad, wrap_pad), (0, 0)), mode="wrap")
                work_pil = Image.fromarray(padded_arr, mode="RGB")

            w_work, h_work = work_pil.size
            lq_tile = t_size // sc
            stride = max(1, int(lq_tile * (1.0 - overlap)))
            pad_h = max(h_work, lq_tile)
            pad_w = max(w_work, lq_tile)
            total_tiles = max(
                1,
                len(tile_positions(pad_h, lq_tile, stride)) * len(tile_positions(pad_w, lq_tile, stride)),
            )

            orig_infer = pipe._infer_tiles
            done_tiles = 0

            def _wrapped_infer(*args: Any, **kwargs: Any) -> Any:
                nonlocal done_tiles
                res = orig_infer(*args, **kwargs)
                done_tiles += 1
                _emit({"event": "tile", "done": min(done_tiles, total_tiles), "total": total_tiles})
                return res

            pipe._infer_tiles = _wrapped_infer
            try:
                out_pil = pipe(
                    work_pil,
                    upscale_factor=sc,
                    creativity=creativity,
                    tile_size=t_size,
                    overlap=overlap,
                ).images[0]
            finally:
                pipe._infer_tiles = orig_infer

            if wrap_pad > 0:
                crop = wrap_pad * sc
                out_pil = out_pil.crop((crop, crop, crop + src_w * sc, crop + src_h * sc))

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
