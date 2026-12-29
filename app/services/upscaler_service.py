"""Local AI Image Upscaler service: Kandinsky ImageSR 2.0 + ONNX GPU/CPU tiled inference, seamless 3D texture mode, alpha preservation, and VRAM coordination."""
from __future__ import annotations

import gc
import hashlib
import importlib.util
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Callable

import numpy as np
from PIL import Image

from ..config import UPSCALE_MODELS_DIR, UPSCALE_PREVIEW_DIR, ensure_directories, sanitize_filename
from ..media_utils import (
    IMAGE_EXTENSIONS,
    format_file_size,
    load_image_pil,
    probe_image_metadata,
)
from ..system_utils import assign_proc_to_job, create_kill_on_close_job, is_unc_path
from .converter_service import _format_ext, _save_pil_image
from .face_restorer import (
    FACE_DETECTOR_META,
    FACE_RESTORE_BY_ID,
    FACE_RESTORE_MODELS,
    FaceRestorer,
)

UPSCALE_MODELS: list[dict[str, Any]] = [
    {
        "id": "kandinsky_sr2_w4a8",
        "name": "Kandinsky ImageSR 2.0",
        "engine": "kandinsky",
        "scale": 4,
        "scales": [1, 2, 4],
        "tag": "Универсальный",
        "desc": "Лучший для фото, портретов, текста, вектора и рендеров (1x / 2x / 4x).",
        "best_for": "Любые фото, портреты, векторная графика, текст, 3D-рендеры",
        "avoid_for": "",
        "filename": "kandinsky_sr2/Kandinsky-ImageSR-2.0-W4A8-ConvRot.safetensors",
        "base_dir": "kandinsky_sr2/base",
        "model_dir": "kandinsky_sr2",
        "hf_repo": "kandinskylab/Kandinsky-ImageSR-2.0-W4A8-ConvRot",
        "hf_filename": "Kandinsky-ImageSR-2.0-W4A8-ConvRot.safetensors",
        "base_repo": "kandinskylab/Kandinsky-ImageSR-2.0",
        "url": "https://huggingface.co/kandinskylab/Kandinsky-ImageSR-2.0-W4A8-ConvRot/resolve/main/Kandinsky-ImageSR-2.0-W4A8-ConvRot.safetensors",
        "sha256": "230402d7e2fb34a3b1babc8bb2f6df7cf4a5e001f72f2a9f063cc4fae6d064fd",
        "min_bytes": 2_000_000_000,
        "size_mb": 2650,
    },
    {
        "id": "neural_sdxl_filter",
        "name": "Neural Render SDXL",
        "engine": "neural_sdxl",
        "scale": 1,
        "scales": [1],
        "tag": "ИИ-Фильтр · 3D",
        "desc": "Улучшает материалы, свет, отражения и микрогеометрию на 3D-рендерах и фото (RealVisXL + ControlNet Tile).",
        "best_for": "3D-рендеры из Blender (EEVEE/Cycles), сырые сцены, фото, релайт и материалы",
        "avoid_for": "",
        "filename": "neural_sdxl/base/unet/diffusion_pytorch_model.fp16.safetensors",
        "base_dir": "neural_sdxl/base",
        "controlnet_dir": "neural_sdxl/controlnet_tile",
        "vae_dir": "neural_sdxl/vae_fp16",
        "model_dir": "neural_sdxl",
        "base_repo": "SG161222/RealVisXL_V5.0_Lightning",
        "controlnet_repo": "xinsir/controlnet-tile-sdxl-1.0",
        "vae_repo": "madebyollin/sdxl-vae-fp16-fix",
        "url": "https://huggingface.co/SG161222/RealVisXL_V5.0_Lightning",
        "sha256": "0000000000000000000000000000000000000000000000000000000000000000",
        "min_bytes": 4_500_000_000,
        "size_mb": 9600,
    },
    {
        "id": "4x_ultrasharp",
        "name": "4x-UltraSharp",
        "engine": "onnx",
        "scale": 4,
        "scales": [2, 4],
        "tag": "3D / Текстуры",
        "desc": "Мгновенный ONNX-апскейл для PBR-текстур, архитектуры и чётких Blender-рендеров.",
        "best_for": "Blender-рендеры, PBR-текстуры, архитектура, чёткие исходники",
        "avoid_for": "",
        "filename": "4x-UltraSharp-fp32-opset17.onnx",
        "url": "https://huggingface.co/Kim2091/UltraSharp/resolve/main/ONNX/4x-UltraSharp-fp32-opset17.onnx",
        "sha256": "c83e0bf4fe1051ec7f2330614aa2edef0ad589d59c718934897a93459b180dd1",
        "min_bytes": 50_000_000,
        "size_mb": 64,
    },
    {
        "id": "realesrgan_x4_anime",
        "name": "RealESRGAN x4 Art",
        "engine": "onnx",
        "scale": 4,
        "scales": [2, 4],
        "tag": "Арт / UI / 2D",
        "desc": "Быстрая модель для 2D-арта, иконок, интерфейсов и стилизованной графики.",
        "best_for": "Иллюстрации, 2D-арт, иконки, UI, стилизованные рендеры",
        "avoid_for": "",
        "filename": "RealESRGAN_x4plus_anime_6B.onnx",
        "url": "https://huggingface.co/deepghs/imgutils-models/resolve/main/real_esrgan/RealESRGAN_x4plus_anime_6B.onnx",
        "sha256": "2648cab4c4343541c1aa291c6754e9e8edbe7a813fffc2a677423dd12cb6b7f7",
        "min_bytes": 12_000_000,
        "size_mb": 17,
    },
]

_MODELS_BY_ID: dict[str, dict[str, Any]] = {m["id"]: m for m in UPSCALE_MODELS}
_WRITABLE_SOURCE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff"}


def compute_upscale_target_size(
    src_w: int,
    src_h: int,
    *,
    model_scale: int = 4,
    scale_mode: str = "4x",
    exact_side: int = 2048,
) -> tuple[int, int]:
    """Calculate final output pixel dimensions for 2x, 4x, or exact longest-side mode."""
    w = max(1, int(src_w))
    h = max(1, int(src_h))
    mode = str(scale_mode or "4x").strip().lower()
    if mode == "exact":
        target = max(64, min(16384, int(exact_side or 2048)))
        longest = max(w, h)
        ratio = target / float(longest)
        return max(1, int(round(w * ratio))), max(1, int(round(h * ratio)))
    if mode == "1x":
        return w, h
    if mode == "2x":
        return w * 2, h * 2
    if mode == "4x":
        return w * 4, h * 4
    sc = max(1, int(model_scale or 4))
    return w * sc, h * sc


def make_tile_weight_mask(
    tile_h: int,
    tile_w: int,
    pad_top: int,
    pad_bottom: int,
    pad_left: int,
    pad_right: int,
) -> np.ndarray:
    """Create a 2D linear feathering weight mask (H, W, 1) with 1.0 on outer image borders."""
    wy = np.ones((tile_h,), dtype=np.float32)
    wx = np.ones((tile_w,), dtype=np.float32)
    if pad_top > 0:
        n = min(pad_top, tile_h)
        wy[:n] = np.minimum(wy[:n], np.linspace(0.01, 1.0, n, dtype=np.float32))
    if pad_bottom > 0:
        n = min(pad_bottom, tile_h)
        wy[tile_h - n :] = np.minimum(wy[tile_h - n :], np.linspace(1.0, 0.01, n, dtype=np.float32))
    if pad_left > 0:
        n = min(pad_left, tile_w)
        wx[:n] = np.minimum(wx[:n], np.linspace(0.01, 1.0, n, dtype=np.float32))
    if pad_right > 0:
        n = min(pad_right, tile_w)
        wx[tile_w - n :] = np.minimum(wx[tile_w - n :], np.linspace(1.0, 0.01, n, dtype=np.float32))
    return (wy[:, None] * wx[None, :])[:, :, None]


def clean_transparent_rgb_edges(
    rgb: np.ndarray, alpha: np.ndarray, iterations: int = 4
) -> np.ndarray:
    """Dilate opaque RGB edge pixels into fully transparent regions to prevent dark halo bleeding."""
    if rgb.ndim != 3 or alpha.ndim != 2:
        return rgb
    opaque = alpha > 0
    if np.all(opaque) or not np.any(opaque):
        return rgb
    out = rgb.copy()
    mask = opaque.copy()
    for _ in range(max(1, int(iterations))):
        if np.all(mask):
            break
        acc = np.zeros_like(out, dtype=np.float32)
        cnt = np.zeros(mask.shape, dtype=np.float32)
        for dy, dx in ((-1, 0), (1, 0), (0, -1), (0, 1)):
            if dy == -1:
                m_src, r_src = mask[1:, :], out[1:, :]
                m_dst, r_dst, c_dst = mask[:-1, :], acc[:-1, :], cnt[:-1, :]
            elif dy == 1:
                m_src, r_src = mask[:-1, :], out[:-1, :]
                m_dst, r_dst, c_dst = mask[1:, :], acc[1:, :], cnt[1:, :]
            elif dx == -1:
                m_src, r_src = mask[:, 1:], out[:, 1:]
                m_dst, r_dst, c_dst = mask[:, :-1], acc[:, :-1], cnt[:, :-1]
            else:
                m_src, r_src = mask[:, :-1], out[:, :-1]
                m_dst, r_dst, c_dst = mask[:, 1:], acc[:, 1:], cnt[:, 1:]
            fill = (~m_dst) & m_src
            if np.any(fill):
                r_dst[fill] += r_src[fill]
                c_dst[fill] += 1.0
        updated = (~mask) & (cnt > 0)
        if not np.any(updated):
            break
        out[updated] = acc[updated] / cnt[updated, None]
        mask[updated] = True
    return out


def upscale_rgb_tiled(
    rgb_float: np.ndarray,
    run_tile_fn: Callable[[np.ndarray], np.ndarray],
    *,
    scale: int = 4,
    tile_size: int = 512,
    overlap: int = 24,
    seamless: bool = False,
    cancel_event: threading.Event | None = None,
    on_tile_progress: Callable[[int, int], None] | None = None,
) -> np.ndarray:
    """Upscale an HxWx3 float32 [0,1] RGB image using feathered overlapping tiles and optional wrap padding."""
    if rgb_float.ndim != 3 or rgb_float.shape[2] != 3:
        raise ValueError("Expected HxWx3 RGB float32 array")
    src_h, src_w, _ = rgb_float.shape
    sc = max(1, int(scale))
    t_size = max(64, int(tile_size))
    ov = max(0, min(int(overlap), t_size // 3))

    wrap_pad = 0
    work = rgb_float.astype(np.float32, copy=False)
    if seamless and src_h > 1 and src_w > 1:
        wrap_pad = max(8, min(max(ov, 16), src_h // 2, src_w // 2))
        work = np.pad(work, ((wrap_pad, wrap_pad), (wrap_pad, wrap_pad), (0, 0)), mode="wrap")

    h, w, _ = work.shape
    step = max(16, t_size - 2 * ov)

    def _axis_starts(length: int) -> list[int]:
        if length <= t_size:
            return [0]
        starts: list[int] = []
        pos = 0
        while True:
            if pos + t_size >= length:
                starts.append(max(0, length - t_size))
                break
            starts.append(pos)
            pos += step
        # Deduplicate preserving order
        return list(dict.fromkeys(starts))

    ys = _axis_starts(h)
    xs = _axis_starts(w)
    total_tiles = len(ys) * len(xs)

    out_acc = np.zeros((h * sc, w * sc, 3), dtype=np.float32)
    weight_acc = np.zeros((h * sc, w * sc, 1), dtype=np.float32)

    done_tiles = 0
    for y0 in ys:
        y1 = min(h, y0 + t_size)
        for x0 in xs:
            if cancel_event is not None and cancel_event.is_set():
                raise RuntimeError("Апскейл отменён")
            x1 = min(w, x0 + t_size)
            tile_in = work[y0:y1, x0:x1, :]
            tile_out = np.asarray(run_tile_fn(tile_in), dtype=np.float32)
            exp_h, exp_w = (y1 - y0) * sc, (x1 - x0) * sc
            if tile_out.shape[0] != exp_h or tile_out.shape[1] != exp_w:
                tile_out = tile_out[:exp_h, :exp_w, :3]

            p_top = (ov * sc) if y0 > 0 else 0
            p_bot = (ov * sc) if y1 < h else 0
            p_left = (ov * sc) if x0 > 0 else 0
            p_right = (ov * sc) if x1 < w else 0
            mask = make_tile_weight_mask(exp_h, exp_w, p_top, p_bot, p_left, p_right)

            oy0, oy1 = y0 * sc, y1 * sc
            ox0, ox1 = x0 * sc, x1 * sc
            out_acc[oy0:oy1, ox0:ox1, :] += tile_out * mask
            weight_acc[oy0:oy1, ox0:ox1, :] += mask

            done_tiles += 1
            if on_tile_progress is not None:
                on_tile_progress(done_tiles, total_tiles)

    np.maximum(weight_acc, 1e-6, out=weight_acc)
    out_acc /= weight_acc
    np.clip(out_acc, 0.0, 1.0, out=out_acc)
    del weight_acc
    blended = out_acc
    if wrap_pad > 0:
        crop = wrap_pad * sc
        blended = blended[crop : crop + src_h * sc, crop : crop + src_w * sc, :].copy()
        del out_acc
    return blended


class UpscalerService:
    """Manages ONNX super-resolution models, downloads, GPU/CPU inference, and batch queue."""

    _IDLE_UNLOAD_SEC = 300.0

    def __init__(self, host_api: Any) -> None:
        self._api = host_api
        self._lock = threading.RLock()
        self._infer_lock = threading.Lock()
        self._session: Any = None
        self._session_key: tuple[str, str] | None = None
        self._actual_provider: str | None = None
        self._kandinsky_proc: subprocess.Popen[str] | None = None
        self._neural_proc: subprocess.Popen[str] | None = None
        self._worker_job = create_kill_on_close_job()
        self._hw_info_cache: dict[str, Any] | None = None
        self._idle_timer: threading.Timer | None = None
        self._batch_running = False
        self._batch_cancel = threading.Event()
        self._downloads: dict[str, threading.Event] = {}
        self._file_dl_locks: dict[str, threading.Lock] = {}
        self._preload_done = False
        self._face_restorer = FaceRestorer(UPSCALE_MODELS_DIR)
        self._staged_files: dict[str, dict[str, Any]] = {}
        self._last_manual_dir: str = ""
        self._cleanup_preview_dir()

    def shutdown(self) -> None:
        self._cancel_idle_timer()
        self._batch_cancel.set()
        with self._lock:
            for ev in self._downloads.values():
                ev.set()
        self._stop_kandinsky_worker(force_fast=True)
        self._stop_neural_worker(force_fast=True)
        self.unload_if_idle()
        self._cleanup_preview_dir()
        job_h = self._worker_job
        self._worker_job = None
        if job_h:
            try:
                import ctypes as _ct

                _k32 = _ct.WinDLL("kernel32", use_last_error=True)
                _k32.CloseHandle.argtypes = [_ct.c_void_p]
                _k32.CloseHandle.restype = _ct.c_bool
                _k32.CloseHandle(_ct.c_void_p(job_h))
            except Exception:
                pass

    def _cleanup_preview_dir(self) -> None:
        with self._lock:
            self._staged_files.clear()
        try:
            if UPSCALE_PREVIEW_DIR.is_dir():
                for child in UPSCALE_PREVIEW_DIR.iterdir():
                    try:
                        if child.is_file():
                            child.unlink(missing_ok=True)
                        elif child.is_dir() and child.name.startswith("tg_"):
                            shutil.rmtree(child, ignore_errors=True)
                    except OSError:
                        pass
        except OSError:
            pass

    @staticmethod
    def _norm_key(path: str | Path) -> str:
        try:
            return str(Path(path).resolve()).lower()
        except OSError:
            return str(path).strip().lower()

    def get_staged_info(self, staged_path: str) -> dict[str, Any] | None:
        key = self._norm_key(staged_path)
        with self._lock:
            info = self._staged_files.get(key)
            if info is None:
                return None
            out = dict(info)
            last_dir = self._last_manual_dir
        p = Path(out["path"])
        if not p.is_file():
            return None
        if last_dir and Path(last_dir).is_dir():
            out["preferred_dir"] = last_dir
        else:
            out["preferred_dir"] = out.get("default_dir") or ""
        return out

    def save_staged_to_path(self, staged_path: str, dest_path: str) -> dict[str, Any]:
        info = self.get_staged_info(staged_path)
        if not info:
            return {"ok": False, "error": "Временный файл результата не найден. Запусти апскейл повторно."}
        raw_dest = str(dest_path or "").strip()
        if not raw_dest:
            return {"ok": False, "error": "Не указан путь сохранения"}
        src = Path(info["path"])
        dest = Path(raw_dest)
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest_ext = dest.suffix.lower()
            src_ext = str(info.get("ext") or src.suffix).lower()
            ext_to_fmt = {
                ".png": "PNG",
                ".jpg": "JPEG",
                ".jpeg": "JPEG",
                ".webp": "WEBP",
                ".tif": "TIFF",
                ".tiff": "TIFF",
            }
            dest_fmt = ext_to_fmt.get(dest_ext)
            src_fmt = ext_to_fmt.get(src_ext)
            if dest_fmt and dest_fmt != src_fmt:
                with Image.open(src) as im:
                    im.load()
                    _save_pil_image(im, dest, dest_fmt, quality=int(info.get("quality") or 92))
            else:
                tmp = dest.with_name(f".{dest.name}.{uuid.uuid4().hex[:8]}.tmp")
                try:
                    shutil.copy2(src, tmp)
                    os.replace(tmp, dest)
                finally:
                    if tmp.exists():
                        try:
                            tmp.unlink(missing_ok=True)
                        except OSError:
                            pass
            with self._lock:
                self._last_manual_dir = str(dest.parent)
                key = self._norm_key(staged_path)
                if key in self._staged_files:
                    self._staged_files[key]["saved_path"] = str(dest)
            return {
                "ok": True,
                "saved_path": str(dest),
                "saved_dir": str(dest.parent),
                "name": dest.name,
            }
        except Exception as exc:
            return {"ok": False, "error": f"Не удалось сохранить файл: {exc}"}

    def save_all_staged_to_dir(self, staged_paths: list[str], dest_dir: str) -> dict[str, Any]:
        raw_dir = str(dest_dir or "").strip()
        if not raw_dir:
            return {"ok": False, "error": "Не выбрана папка сохранения"}
        target_dir = Path(raw_dir)
        try:
            target_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            return {"ok": False, "error": f"Не удалось создать папку: {exc}"}

        saved_map: dict[str, str] = {}
        errors: list[str] = []
        for raw in staged_paths or []:
            info = self.get_staged_info(str(raw))
            if not info:
                continue
            suggested = sanitize_filename(str(info.get("suggested_name") or Path(info["path"]).name))
            base_path = target_dir / suggested
            stem = base_path.stem
            ext = base_path.suffix or str(info.get("ext") or ".png")
            out_path = target_dir / f"{stem}{ext}"
            n = 2
            while out_path.exists():
                out_path = target_dir / f"{stem}_{n}{ext}"
                n += 1
            res = self.save_staged_to_path(info["path"], str(out_path))
            if res.get("ok"):
                saved_map[info["path"]] = str(res["saved_path"])
            elif res.get("error"):
                errors.append(str(res["error"]))

        if not saved_map:
            return {"ok": False, "error": errors[0] if errors else "Нет готовых результатов для сохранения"}
        with self._lock:
            self._last_manual_dir = str(target_dir)
        return {
            "ok": True,
            "saved_count": len(saved_map),
            "saved_dir": str(target_dir),
            "saved_map": saved_map,
            "errors": errors,
        }

    def clear_staged(self, staged_paths: list[str] | None = None) -> dict[str, Any]:
        removed = 0
        if staged_paths is None:
            if self._batch_running:
                return {"ok": False, "error": "Апскейл выполняется"}
            with self._lock:
                items = list(self._staged_files.values())
                self._staged_files.clear()
            for info in items:
                p = Path(info["path"])
                if p.is_file():
                    try:
                        p.unlink(missing_ok=True)
                        removed += 1
                    except OSError:
                        pass
            return {"ok": True, "removed": removed}

        for raw in staged_paths:
            key = self._norm_key(str(raw))
            with self._lock:
                info = self._staged_files.pop(key, None)
            if info:
                p = Path(info["path"])
                if p.is_file():
                    try:
                        p.unlink(missing_ok=True)
                        removed += 1
                    except OSError:
                        pass
        return {"ok": True, "removed": removed}

    def is_batch_running(self) -> bool:
        with self._lock:
            return bool(self._batch_running)

    def is_busy(self) -> bool:
        with self._lock:
            return bool(self._batch_running or self._downloads)

    def _cancel_idle_timer(self) -> None:
        with self._lock:
            if self._idle_timer is not None:
                try:
                    self._idle_timer.cancel()
                except Exception:
                    pass
                self._idle_timer = None

    def _schedule_idle_unload(self) -> None:
        with self._lock:
            if self._idle_timer is not None:
                try:
                    self._idle_timer.cancel()
                except Exception:
                    pass
            t = threading.Timer(self._IDLE_UNLOAD_SEC, self.unload_if_idle)
            t.daemon = True
            self._idle_timer = t
            t.start()

    def _stop_worker_proc(
        self,
        attr: str,
        *,
        force_fast: bool = False,
        close_streams: bool = True,
    ) -> bool:
        with self._lock:
            proc = getattr(self, attr, None)
            if close_streams:
                setattr(self, attr, None)
        if proc is None:
            return False
        try:
            if proc.poll() is None:
                if force_fast:
                    proc.kill()
                    if close_streams:
                        try:
                            proc.wait(timeout=1.5)
                        except Exception:
                            pass
                else:
                    try:
                        if proc.stdin:
                            proc.stdin.write('{"cmd":"quit"}\n')
                            proc.stdin.flush()
                        proc.wait(timeout=2.0)
                    except Exception:
                        proc.kill()
                        try:
                            proc.wait(timeout=1.5)
                        except Exception:
                            pass
        except Exception:
            pass
        finally:
            if close_streams:
                for stream in (getattr(proc, "stdin", None), getattr(proc, "stdout", None)):
                    if stream is not None:
                        try:
                            stream.close()
                        except Exception:
                            pass
        return True

    def _stop_kandinsky_worker(self, *, force_fast: bool = False) -> bool:
        return self._stop_worker_proc("_kandinsky_proc", force_fast=force_fast)

    def _stop_neural_worker(self, *, force_fast: bool = False) -> bool:
        return self._stop_worker_proc("_neural_proc", force_fast=force_fast)

    def unload_model(self) -> bool:
        with self._infer_lock:
            with self._lock:
                sess = self._session
                self._session = None
                self._session_key = None
                self._actual_provider = None
            unloaded_face = self._face_restorer.unload()
            unloaded_k = self._stop_kandinsky_worker()
            unloaded_n = self._stop_neural_worker()
        unloaded_any = unloaded_face or unloaded_k or unloaded_n
        if sess is not None:
            del sess
            gc.collect()
            unloaded_any = True
        return unloaded_any

    def unload_if_idle(self) -> bool:
        with self._lock:
            if self._batch_running:
                return False
        if not self._infer_lock.acquire(blocking=False):
            return False
        try:
            with self._lock:
                if self._batch_running:
                    return False
                sess = self._session
                self._session = None
                self._session_key = None
                self._actual_provider = None
            unloaded_face = self._face_restorer.unload()
            unloaded_k = self._stop_kandinsky_worker()
            unloaded_n = self._stop_neural_worker()
        finally:
            self._infer_lock.release()
        unloaded_any = unloaded_face or unloaded_k or unloaded_n
        if sess is not None:
            del sess
            gc.collect()
            unloaded_any = True
        return unloaded_any

    # ------------------------------------------------------------------
    # Provider / Hardware Detection
    # ------------------------------------------------------------------
    def _ensure_ort_dlls(self) -> None:
        if self._preload_done:
            return
        self._preload_done = True
        try:
            import onnxruntime as ort

            preload = getattr(ort, "preload_dlls", None)
            if callable(preload):
                preload(cuda=True, cudnn=True, msvc=True)
        except Exception:
            pass

    def get_hardware_info(self) -> dict[str, Any]:
        cached = self._hw_info_cache
        if cached is not None:
            return dict(cached)
        self._ensure_ort_dlls()
        providers: list[str] = []
        try:
            import onnxruntime as ort

            providers = list(ort.get_available_providers())
        except Exception:
            providers = []
        has_cuda = "CUDAExecutionProvider" in providers
        has_dml = "DmlExecutionProvider" in providers
        gpu_provider = "CUDAExecutionProvider" if has_cuda else ("DmlExecutionProvider" if has_dml else "")
        gpu_label = "CUDA GPU" if has_cuda else ("DirectML GPU" if has_dml else "CPU")
        kandinsky_ready = bool(
            importlib.util.find_spec("torch") is not None
            and importlib.util.find_spec("kandinsky_image_sr") is not None
        )
        info = {
            "gpu_available": bool(gpu_provider),
            "gpu_provider": gpu_provider,
            "gpu_label": gpu_label,
            "providers": providers,
            "kandinsky_runtime": kandinsky_ready,
        }
        self._hw_info_cache = info
        return dict(info)

    # ------------------------------------------------------------------
    # Model Catalog & Download Manager
    # ------------------------------------------------------------------
    @staticmethod
    def _model_path(model_id: str) -> Path:
        if model_id in _MODELS_BY_ID:
            return UPSCALE_MODELS_DIR / _MODELS_BY_ID[model_id]["filename"]
        if model_id in FACE_RESTORE_BY_ID:
            return UPSCALE_MODELS_DIR / FACE_RESTORE_BY_ID[model_id]["filename"]
        if model_id == FACE_DETECTOR_META["id"]:
            return UPSCALE_MODELS_DIR / FACE_DETECTOR_META["filename"]
        raise KeyError(model_id)

    @staticmethod
    def _file_installed(meta: dict[str, Any]) -> tuple[bool, int]:
        if meta.get("engine") == "kandinsky":
            w_path = UPSCALE_MODELS_DIR / meta["filename"]
            base_dir = UPSCALE_MODELS_DIR / meta["base_dir"]
            idx_path = base_dir / "model_index.json"
            vae_path = base_dir / "vae" / "diffusion_pytorch_model.safetensors"
            try:
                if w_path.is_file() and idx_path.is_file() and vae_path.is_file():
                    w_sz = w_path.stat().st_size
                    v_sz = vae_path.stat().st_size
                    return w_sz >= int(meta["min_bytes"]) and v_sz > 100_000_000, w_sz + v_sz
            except OSError:
                pass
            return False, 0
        if meta.get("engine") == "neural_sdxl":
            unet_path = UPSCALE_MODELS_DIR / meta["filename"]
            base_dir = UPSCALE_MODELS_DIR / meta["base_dir"]
            cn_path = UPSCALE_MODELS_DIR / meta["controlnet_dir"] / "diffusion_pytorch_model.safetensors"
            vae_path = UPSCALE_MODELS_DIR / meta["vae_dir"] / "diffusion_pytorch_model.safetensors"
            te1_path = base_dir / "text_encoder" / "model.fp16.safetensors"
            te2_path = base_dir / "text_encoder_2" / "model.fp16.safetensors"
            try:
                if (
                    unet_path.is_file()
                    and cn_path.is_file()
                    and vae_path.is_file()
                    and te1_path.is_file()
                    and te2_path.is_file()
                    and (base_dir / "model_index.json").is_file()
                ):
                    u_sz = unet_path.stat().st_size
                    c_sz = cn_path.stat().st_size
                    v_sz = vae_path.stat().st_size
                    t_sz = te1_path.stat().st_size + te2_path.stat().st_size
                    ok = u_sz >= int(meta["min_bytes"]) and c_sz > 2_000_000_000 and v_sz > 100_000_000
                    return ok, u_sz + c_sz + v_sz + t_sz
            except OSError:
                pass
            return False, 0
        p = UPSCALE_MODELS_DIR / meta["filename"]
        try:
            if p.is_file():
                sz = p.stat().st_size
                return sz >= int(meta["min_bytes"]), sz
        except OSError:
            pass
        return False, 0

    @staticmethod
    def _format_est_mb(size_mb: int | float) -> str:
        mb = float(size_mb or 0)
        if mb >= 1000:
            return f"~{mb / 1000.0:.1f} ГБ"
        return f"~{int(round(mb))} МБ"

    def get_models_status(self) -> dict[str, Any]:
        ensure_directories()
        with self._lock:
            active_dls = set(self._downloads.keys())
        items: list[dict[str, Any]] = []
        for meta in UPSCALE_MODELS:
            installed, actual_size = self._file_installed(meta)
            engine = str(meta.get("engine") or "onnx")
            scales = list(meta.get("scales") or ([1, 2, 4] if engine == "kandinsky" else [2, 4]))
            items.append(
                {
                    "id": meta["id"],
                    "name": meta["name"],
                    "engine": engine,
                    "scale": meta["scale"],
                    "scales": scales,
                    "tag": meta["tag"],
                    "desc": meta["desc"],
                    "best_for": meta.get("best_for", ""),
                    "avoid_for": meta.get("avoid_for", ""),
                    "size_mb": meta["size_mb"],
                    "installed": installed,
                    "downloading": meta["id"] in active_dls,
                    "size_label": format_file_size(actual_size) if installed else self._format_est_mb(meta["size_mb"]),
                }
            )

        det_ok, det_size = self._file_installed(FACE_DETECTOR_META)
        face_items: list[dict[str, Any]] = []
        for meta in FACE_RESTORE_MODELS:
            m_ok, m_size = self._file_installed(meta)
            installed = bool(m_ok and det_ok)
            est_mb = int(meta["size_mb"]) + (0 if det_ok else int(FACE_DETECTOR_META["size_mb"]))
            face_items.append(
                {
                    "id": meta["id"],
                    "name": meta["name"],
                    "tag": meta["tag"],
                    "desc": meta["desc"],
                    "best_for": meta.get("best_for", ""),
                    "size_mb": est_mb,
                    "installed": installed,
                    "downloading": meta["id"] in active_dls,
                    "supports_fidelity": bool(meta.get("supports_fidelity", False)),
                    "size_label": format_file_size(m_size + (det_size if det_ok else 0)) if installed else self._format_est_mb(est_mb),
                }
            )
        return {
            "models": items,
            "face_models": face_items,
            "hardware": self.get_hardware_info(),
        }

    def _get_file_dl_lock(self, filename: str) -> threading.Lock:
        with self._lock:
            lock = self._file_dl_locks.get(filename)
            if lock is None:
                lock = threading.Lock()
                self._file_dl_locks[filename] = lock
            return lock

    def _download_single_verified_file(
        self,
        meta: dict[str, Any],
        *,
        emit_model_id: str,
        cancel_ev: threading.Event,
        pct_base: int = 0,
        pct_span: int = 100,
    ) -> None:
        dest = UPSCALE_MODELS_DIR / meta["filename"]
        file_lock = self._get_file_dl_lock(meta["filename"])
        with file_lock:
            if cancel_ev.is_set():
                raise RuntimeError("Загрузка отменена")
            if dest.is_file() and dest.stat().st_size >= int(meta["min_bytes"]):
                return
            tmp = dest.with_name(f"{dest.name}.{uuid.uuid4().hex[:8]}.tmp")
            try:
                self._api._emit(
                    "upscaler_model_progress",
                    {
                        "model_id": emit_model_id,
                        "status": "downloading",
                        "percent": pct_base,
                        "message": f"Подключение ({meta['name']})...",
                    },
                    target="main",
                )
                req = urllib.request.Request(meta["url"], headers={"User-Agent": "MultiTool/1.0"})
                hasher = hashlib.sha256()
                total_read = 0
                with urllib.request.urlopen(req, timeout=90) as resp:
                    total_len = int(resp.headers.get("Content-Length") or 0)
                    last_emit = 0.0
                    with tmp.open("wb") as fh:
                        while True:
                            if cancel_ev.is_set():
                                raise RuntimeError("Загрузка отменена")
                            chunk = resp.read(131072)
                            if not chunk:
                                break
                            fh.write(chunk)
                            hasher.update(chunk)
                            total_read += len(chunk)
                            now = time.monotonic()
                            if now - last_emit >= 0.15:
                                last_emit = now
                                frac = (total_read / total_len) if total_len > 0 else 0.0
                                pct = min(99, int(round(pct_base + frac * pct_span)))
                                self._api._emit(
                                    "upscaler_model_progress",
                                    {
                                        "model_id": emit_model_id,
                                        "status": "downloading",
                                        "percent": pct,
                                        "message": f"Скачивание {meta['name']}: {format_file_size(total_read)}"
                                        + (f" / {format_file_size(total_len)}" if total_len else ""),
                                    },
                                    target="main",
                                )
                if cancel_ev.is_set():
                    raise RuntimeError("Загрузка отменена")
                if total_read < int(meta["min_bytes"]):
                    raise RuntimeError(f"Скачанный файл {meta['name']} повреждён или неполный")
                digest = hasher.hexdigest().lower()
                if digest != str(meta["sha256"]).lower():
                    raise RuntimeError(f"Контрольная сумма SHA-256 ({meta['name']}) не совпала")
                tmp.replace(dest)
            finally:
                if tmp.exists():
                    try:
                        tmp.unlink(missing_ok=True)
                    except OSError:
                        pass

    def download_model(self, model_id: str) -> dict[str, Any]:
        req_id = str(model_id or "").strip()
        is_face = req_id in FACE_RESTORE_BY_ID
        meta = FACE_RESTORE_BY_ID.get(req_id) if is_face else _MODELS_BY_ID.get(req_id)
        if not meta:
            return {"ok": False, "error": "Неизвестная модель апскейла"}
        mid = meta["id"]

        main_ok, _ = self._file_installed(meta)
        det_ok, _ = self._file_installed(FACE_DETECTOR_META) if is_face else (True, 0)
        if main_ok and det_ok:
            return {"ok": True, "already_installed": True, "status": self.get_models_status()}

        with self._lock:
            if mid in self._downloads:
                return {"ok": False, "error": "Загрузка этой модели уже идёт"}
            cancel_ev = threading.Event()
            self._downloads[mid] = cancel_ev

        def _worker() -> None:
            ensure_directories()
            try:
                if meta.get("engine") == "kandinsky":
                    from huggingface_hub import hf_hub_download, snapshot_download

                    model_root = UPSCALE_MODELS_DIR / meta["model_dir"]
                    base_dir = UPSCALE_MODELS_DIR / meta["base_dir"]
                    model_root.mkdir(parents=True, exist_ok=True)
                    self._api._emit(
                        "upscaler_model_progress",
                        {
                            "model_id": mid,
                            "status": "downloading",
                            "percent": 5,
                            "message": "Скачивание конфига и FLUX VAE (~335 МБ)...",
                        },
                        target="main",
                    )
                    if cancel_ev.is_set():
                        raise RuntimeError("Загрузка отменена")
                    snapshot_download(
                        repo_id=meta["base_repo"],
                        local_dir=str(base_dir),
                        ignore_patterns=["transformer/*.safetensors*", "transformer/*.bin*", "*.md", "assets/*"],
                    )
                    if cancel_ev.is_set():
                        raise RuntimeError("Загрузка отменена")
                    self._api._emit(
                        "upscaler_model_progress",
                        {
                            "model_id": mid,
                            "status": "downloading",
                            "percent": 20,
                            "message": "Скачивание Kandinsky W4A8-ConvRot (~2.3 ГБ)...",
                        },
                        target="main",
                    )
                    hf_hub_download(
                        repo_id=meta["hf_repo"],
                        filename=meta["hf_filename"],
                        local_dir=str(model_root),
                    )
                    if cancel_ev.is_set():
                        raise RuntimeError("Загрузка отменена")
                elif meta.get("engine") == "neural_sdxl":
                    from huggingface_hub import snapshot_download

                    base_dir = UPSCALE_MODELS_DIR / meta["base_dir"]
                    cn_dir = UPSCALE_MODELS_DIR / meta["controlnet_dir"]
                    vae_dir = UPSCALE_MODELS_DIR / meta["vae_dir"]
                    self._api._emit(
                        "upscaler_model_progress",
                        {
                            "model_id": mid,
                            "status": "downloading",
                            "percent": 5,
                            "message": "Скачивание FP16 VAE (~335 МБ)...",
                        },
                        target="main",
                    )
                    if cancel_ev.is_set():
                        raise RuntimeError("Загрузка отменена")
                    snapshot_download(
                        repo_id=meta["vae_repo"],
                        local_dir=str(vae_dir),
                        allow_patterns=["config.json", "diffusion_pytorch_model.safetensors"],
                    )
                    if cancel_ev.is_set():
                        raise RuntimeError("Загрузка отменена")
                    self._api._emit(
                        "upscaler_model_progress",
                        {
                            "model_id": mid,
                            "status": "downloading",
                            "percent": 15,
                            "message": "Скачивание ControlNet Tile SDXL (~2.5 ГБ)...",
                        },
                        target="main",
                    )
                    snapshot_download(
                        repo_id=meta["controlnet_repo"],
                        local_dir=str(cn_dir),
                        allow_patterns=["config.json", "diffusion_pytorch_model.safetensors"],
                    )
                    if cancel_ev.is_set():
                        raise RuntimeError("Загрузка отменена")
                    self._api._emit(
                        "upscaler_model_progress",
                        {
                            "model_id": mid,
                            "status": "downloading",
                            "percent": 40,
                            "message": "Скачивание RealVisXL V5.0 Lightning FP16 (~6.8 ГБ)...",
                        },
                        target="main",
                    )
                    snapshot_download(
                        repo_id=meta["base_repo"],
                        local_dir=str(base_dir),
                        allow_patterns=[
                            "model_index.json",
                            "scheduler/*",
                            "tokenizer/*",
                            "tokenizer_2/*",
                            "text_encoder/config.json",
                            "text_encoder/model.fp16.safetensors",
                            "text_encoder_2/config.json",
                            "text_encoder_2/model.fp16.safetensors",
                            "unet/config.json",
                            "unet/diffusion_pytorch_model.fp16.safetensors",
                            "vae/config.json",
                            "vae/diffusion_pytorch_model.fp16.safetensors",
                        ],
                    )
                    if cancel_ev.is_set():
                        raise RuntimeError("Загрузка отменена")
                elif is_face and not det_ok:
                    self._download_single_verified_file(
                        FACE_DETECTOR_META,
                        emit_model_id=mid,
                        cancel_ev=cancel_ev,
                        pct_base=0,
                        pct_span=10,
                    )
                    self._download_single_verified_file(
                        meta,
                        emit_model_id=mid,
                        cancel_ev=cancel_ev,
                        pct_base=10,
                        pct_span=90,
                    )
                else:
                    self._download_single_verified_file(
                        meta,
                        emit_model_id=mid,
                        cancel_ev=cancel_ev,
                        pct_base=0,
                        pct_span=100,
                    )
                with self._lock:
                    self._downloads.pop(mid, None)
                ok_installed, _ = self._file_installed(meta)
                if is_face:
                    det_now, _ = self._file_installed(FACE_DETECTOR_META)
                    ok_installed = ok_installed and det_now
                if not ok_installed:
                    raise RuntimeError(f"Файлы модели {meta['name']} не найдены после загрузки")
                self._api._emit(
                    "upscaler_model_progress",
                    {
                        "model_id": mid,
                        "status": "ready",
                        "percent": 100,
                        "message": f"Модель {meta['name']} готова",
                        "models_status": self.get_models_status(),
                    },
                    target="main",
                )
            except Exception as exc:
                cancelled = cancel_ev.is_set()
                with self._lock:
                    self._downloads.pop(mid, None)
                self._api._emit(
                    "upscaler_model_progress",
                    {
                        "model_id": mid,
                        "status": "cancelled" if cancelled else "error",
                        "percent": 0,
                        "error": "" if cancelled else str(exc),
                        "message": "Загрузка отменена" if cancelled else f"Ошибка: {exc}",
                        "models_status": self.get_models_status(),
                    },
                    target="main",
                )

        threading.Thread(target=_worker, daemon=True, name=f"MultiTool-UpscaleDL-{mid}").start()
        return {"ok": True, "downloading": True}

    def cancel_model_download(self, model_id: str) -> dict[str, Any]:
        with self._lock:
            ev = self._downloads.get(str(model_id or "").strip())
            if ev is not None:
                ev.set()
                return {"ok": True}
        return {"ok": False}

    def delete_model(self, model_id: str) -> dict[str, Any]:
        req_id = str(model_id or "").strip()
        is_face = req_id in FACE_RESTORE_BY_ID
        meta = FACE_RESTORE_BY_ID.get(req_id) if is_face else _MODELS_BY_ID.get(req_id)
        if not meta:
            return {"ok": False, "error": "Неизвестная модель"}
        mid = meta["id"]
        with self._lock:
            if self._batch_running:
                return {"ok": False, "error": "Нельзя удалять модель во время апскейла"}
            if mid in self._downloads:
                return {"ok": False, "error": "Нельзя удалить модель во время её загрузки"}

        # Strict lock order: _infer_lock -> _lock (prevents AB-BA deadlock with unload_if_idle/_worker)
        sess_to_drop = None
        with self._infer_lock:
            with self._lock:
                if self._batch_running:
                    return {"ok": False, "error": "Нельзя удалять модель во время апскейла"}
                if mid in self._downloads:
                    return {"ok": False, "error": "Нельзя удалить модель во время её загрузки"}
                if not is_face and self._session_key and self._session_key[0] == mid:
                    sess_to_drop = self._session
                    self._session = None
                    self._session_key = None
                    if hasattr(self, "_actual_provider"):
                        self._actual_provider = None
            if is_face:
                self._face_restorer.unload_model(mid)
            if not is_face and meta.get("engine") == "kandinsky":
                self._stop_kandinsky_worker()
            if not is_face and meta.get("engine") == "neural_sdxl":
                self._stop_neural_worker()
            if sess_to_drop is not None:
                del sess_to_drop
                gc.collect()
            try:
                if not is_face and meta.get("engine") in ("kandinsky", "neural_sdxl") and meta.get("model_dir"):
                    k_dir = UPSCALE_MODELS_DIR / meta["model_dir"]
                    if k_dir.exists():
                        shutil.rmtree(k_dir)
                else:
                    p = self._model_path(mid)
                    if p.exists():
                        p.unlink(missing_ok=True)
                # Clean up shared face detector only if no face models remain or are downloading
                if is_face:
                    with self._lock:
                        face_dl_active = any(k in FACE_RESTORE_BY_ID for k in self._downloads)
                    if not face_dl_active and not any(
                        self._file_installed(fm)[0] for fm in FACE_RESTORE_MODELS
                    ):
                        self._face_restorer.unload()
                        det_p = UPSCALE_MODELS_DIR / FACE_DETECTOR_META["filename"]
                        if det_p.exists():
                            det_p.unlink(missing_ok=True)
            except OSError as exc:
                return {"ok": False, "error": f"Не удалось удалить файл модели: {exc}"}
        return {"ok": True, "models_status": self.get_models_status()}

    # ------------------------------------------------------------------
    # ONNX Session & Inference
    # ------------------------------------------------------------------
    def _ensure_session(self, model_id: str, device: str) -> tuple[Any, str]:
        self._ensure_ort_dlls()
        meta = _MODELS_BY_ID[model_id]
        model_path = self._model_path(model_id)
        if not model_path.is_file() or model_path.stat().st_size < int(meta["min_bytes"]):
            raise RuntimeError(f"Модель {meta['name']} не установлена. Скачай её в боковой панели.")

        hw = self.get_hardware_info()
        dev = str(device or "auto").strip().lower()
        if dev == "cpu" or not hw["gpu_available"]:
            providers = ["CPUExecutionProvider"]
            resolved_dev = "cpu"
        else:
            providers = [hw["gpu_provider"], "CPUExecutionProvider"]
            resolved_dev = hw["gpu_provider"]

        key = (model_id, resolved_dev)
        self._stop_kandinsky_worker()
        self._stop_neural_worker()
        with self._lock:
            if self._session is not None and self._session_key == key:
                return self._session, (self._actual_provider or "CPUExecutionProvider")
            if self._session is not None:
                old = self._session
                self._session = None
                self._session_key = None
                self._actual_provider = None
                del old
                gc.collect()

        import onnxruntime as ort

        sess_opts = ort.SessionOptions()
        sess_opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        if resolved_dev == "cpu":
            sess_opts.intra_op_num_threads = max(1, (os.cpu_count() or 4) // 2)

        try:
            sess = ort.InferenceSession(str(model_path), sess_options=sess_opts, providers=providers)
        except Exception:
            if resolved_dev != "cpu":
                resolved_dev = "cpu"
                key = (model_id, resolved_dev)
                sess = ort.InferenceSession(
                    str(model_path), sess_options=sess_opts, providers=["CPUExecutionProvider"]
                )
            else:
                raise

        active_providers = sess.get_providers()
        actual_dev = active_providers[0] if active_providers else "CPUExecutionProvider"
        with self._lock:
            self._session = sess
            self._session_key = key
            self._actual_provider = actual_dev
        return sess, actual_dev

    @staticmethod
    def _make_session_runner(session: Any, model_scale: int) -> Callable[[np.ndarray], np.ndarray]:
        inp_meta = session.get_inputs()[0]
        inp_name = inp_meta.name
        out_name = session.get_outputs()[0].name
        use_fp16 = "float16" in str(inp_meta.type or "").lower()
        in_dtype = np.float16 if use_fp16 else np.float32

        shape = list(inp_meta.shape or [])
        fixed_h = shape[2] if len(shape) == 4 and isinstance(shape[2], int) and shape[2] > 0 else None
        fixed_w = shape[3] if len(shape) == 4 and isinstance(shape[3], int) and shape[3] > 0 else None

        def _run_tile(tile_hwc: np.ndarray) -> np.ndarray:
            th, tw, _ = tile_hwc.shape
            arr = tile_hwc
            pad_h = 0
            pad_w = 0
            if fixed_h is not None:
                if th < fixed_h:
                    pad_h = fixed_h - th
            elif th % 2 != 0:
                # Models like RealESRGAN x2plus use pixel_unshuffle(2) and require even H/W
                pad_h = 1
            if fixed_w is not None:
                if tw < fixed_w:
                    pad_w = fixed_w - tw
            elif tw % 2 != 0:
                pad_w = 1
            if pad_h > 0 or pad_w > 0:
                arr = np.pad(arr, ((0, pad_h), (0, pad_w), (0, 0)), mode="edge")
            nchw = np.transpose(arr, (2, 0, 1))[None, :, :, :].astype(in_dtype, copy=False)
            out = session.run([out_name], {inp_name: nchw})[0]
            out_hwc = np.transpose(out[0], (1, 2, 0)).astype(np.float32, copy=False)
            if pad_h > 0 or pad_w > 0:
                out_hwc = out_hwc[: th * model_scale, : tw * model_scale, :]
            return np.clip(out_hwc, 0.0, 1.0)

        return _run_tile

    # ------------------------------------------------------------------
    # Kandinsky ImageSR 2.0 (Isolated Subprocess Worker)
    # ------------------------------------------------------------------
    def _ensure_kandinsky_worker(
        self, model_id: str, cancel_event: threading.Event | None = None
    ) -> subprocess.Popen[str]:
        if cancel_event is not None and cancel_event.is_set():
            raise RuntimeError("Апскейл отменён")
        meta = _MODELS_BY_ID[model_id]
        installed, _ = self._file_installed(meta)
        if not installed:
            raise RuntimeError(f"Модель {meta['name']} не установлена. Скачай её в боковой панели.")
        if importlib.util.find_spec("torch") is None or importlib.util.find_spec("kandinsky_image_sr") is None:
            raise RuntimeError(
                "Не установлены зависимости Kandinsky ImageSR 2.0 (torch / kandinsky-image-sr[convrot])."
            )

        self._stop_neural_worker()
        self._face_restorer.unload()
        with self._lock:
            if self._session is not None:
                old_s = self._session
                self._session = None
                self._session_key = None
                self._actual_provider = None
                del old_s
                gc.collect()
            if self._kandinsky_proc is not None and self._kandinsky_proc.poll() is None:
                return self._kandinsky_proc

        if cancel_event is not None and cancel_event.is_set():
            raise RuntimeError("Апскейл отменён")

        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        worker_env = dict(os.environ)
        worker_env["PYTHONUTF8"] = "1"
        worker_env["PYTHONIOENCODING"] = "utf-8"
        worker_env["HF_HUB_DISABLE_PROGRESS_BARS"] = "1"
        worker_env["TQDM_DISABLE"] = "1"
        proc = subprocess.Popen(
            [sys.executable, "-m", "app.services.kandinsky_worker"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            bufsize=1,
            env=worker_env,
            cwd=str(Path(__file__).resolve().parent.parent.parent),
            creationflags=creationflags,
        )
        assign_proc_to_job(self._worker_job, proc.pid)
        with self._lock:
            if cancel_event is not None and cancel_event.is_set():
                try:
                    proc.kill()
                except Exception:
                    pass
                raise RuntimeError("Апскейл отменён")
            self._kandinsky_proc = proc
        return proc

    def _run_kandinsky_pil(
        self,
        model_id: str,
        rgb_pil: Image.Image,
        *,
        device: str = "auto",
        upscale_factor: int = 4,
        creativity: int = 4,
        tile_size: int = 1024,
        overlap: float = 0.25,
        seamless: bool = False,
        cancel_event: threading.Event | None = None,
        on_tile_progress: Callable[[int, int], None] | None = None,
    ) -> tuple[Image.Image, str]:
        if cancel_event is not None and cancel_event.is_set():
            raise RuntimeError("Апскейл отменён")
        meta = _MODELS_BY_ID[model_id]
        proc = self._ensure_kandinsky_worker(model_id, cancel_event=cancel_event)
        if proc.stdin is None or proc.stdout is None:
            raise RuntimeError("Не удалось открыть каналы обмена с Kandinsky worker")

        UPSCALE_PREVIEW_DIR.mkdir(parents=True, exist_ok=True)
        token = uuid.uuid4().hex[:10]
        src_tmp = UPSCALE_PREVIEW_DIR / f".k_in_{token}.png"
        dst_tmp = UPSCALE_PREVIEW_DIR / f".k_out_{token}.png"
        try:
            rgb_pil.save(src_tmp, format="PNG", compress_level=1)
            if cancel_event is not None and cancel_event.is_set():
                raise RuntimeError("Апскейл отменён")
            payload = {
                "cmd": "upscale",
                "base_dir": str((UPSCALE_MODELS_DIR / meta["base_dir"]).resolve()),
                "weights_path": str((UPSCALE_MODELS_DIR / meta["filename"]).resolve()),
                "device": device,
                "src_path": str(src_tmp.resolve()),
                "dst_path": str(dst_tmp.resolve()),
                "upscale_factor": int(upscale_factor),
                "creativity": int(creativity),
                "tile_size": int(tile_size),
                "overlap": float(overlap),
                "seamless": bool(seamless),
            }
            proc.stdin.write(json.dumps(payload, ensure_ascii=True) + "\n")
            proc.stdin.flush()

            provider_label = "CUDAExecutionProvider"
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    self._stop_kandinsky_worker(force_fast=True)
                    raise RuntimeError("Апскейл отменён")
                line = proc.stdout.readline()
                if not line:
                    self._stop_kandinsky_worker(force_fast=True)
                    if cancel_event is not None and cancel_event.is_set():
                        raise RuntimeError("Апскейл отменён")
                    raise RuntimeError("Kandinsky worker завершился неожиданно")
                try:
                    msg = json.loads(line)
                except Exception:
                    continue
                ev = msg.get("event")
                if ev == "tile":
                    if on_tile_progress is not None:
                        on_tile_progress(int(msg.get("done") or 1), int(msg.get("total") or 1))
                elif ev == "done":
                    if not msg.get("ok"):
                        err_msg = str(msg.get("error") or "Ошибка инференса Kandinsky")
                        if "out of memory" in err_msg.lower() or "cuda" in err_msg.lower():
                            self._stop_kandinsky_worker(force_fast=True)
                        raise RuntimeError(err_msg)
                    provider_label = str(msg.get("provider") or provider_label)
                    break

            with Image.open(dst_tmp) as out_im:
                out_pil = out_im.convert("RGB")
                out_pil.load()
            return out_pil, provider_label
        finally:
            for p in (src_tmp, dst_tmp):
                if p.exists():
                    try:
                        p.unlink(missing_ok=True)
                    except OSError:
                        pass

    # ------------------------------------------------------------------
    # Neural Render SDXL AI Filter (Isolated Subprocess Worker)
    # ------------------------------------------------------------------
    def _ensure_neural_worker(
        self, model_id: str, cancel_event: threading.Event | None = None
    ) -> subprocess.Popen[str]:
        if cancel_event is not None and cancel_event.is_set():
            raise RuntimeError("Обработка отменена")
        meta = _MODELS_BY_ID[model_id]
        installed, _ = self._file_installed(meta)
        if not installed:
            raise RuntimeError(f"Модель {meta['name']} не установлена. Скачай её в боковой панели.")
        if (
            importlib.util.find_spec("torch") is None
            or importlib.util.find_spec("diffusers") is None
            or importlib.util.find_spec("accelerate") is None
        ):
            raise RuntimeError("Не установлены зависимости Neural Render (torch / diffusers / accelerate).")

        self._stop_kandinsky_worker()
        self._face_restorer.unload()
        with self._lock:
            if self._session is not None:
                old_s = self._session
                self._session = None
                self._session_key = None
                self._actual_provider = None
                del old_s
                gc.collect()
            if self._neural_proc is not None and self._neural_proc.poll() is None:
                return self._neural_proc

        if cancel_event is not None and cancel_event.is_set():
            raise RuntimeError("Обработка отменена")

        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        worker_env = dict(os.environ)
        worker_env["PYTHONUTF8"] = "1"
        worker_env["PYTHONIOENCODING"] = "utf-8"
        worker_env["HF_HUB_DISABLE_PROGRESS_BARS"] = "1"
        worker_env["TQDM_DISABLE"] = "1"
        proc = subprocess.Popen(
            [sys.executable, "-m", "app.services.neural_filter_worker"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            bufsize=1,
            env=worker_env,
            cwd=str(Path(__file__).resolve().parent.parent.parent),
            creationflags=creationflags,
        )
        assign_proc_to_job(self._worker_job, proc.pid)
        with self._lock:
            if cancel_event is not None and cancel_event.is_set():
                try:
                    proc.kill()
                except Exception:
                    pass
                raise RuntimeError("Обработка отменена")
            self._neural_proc = proc
        return proc

    def _run_neural_filter_pil(
        self,
        model_id: str,
        rgb_pil: Image.Image,
        *,
        device: str = "auto",
        style: str = "photoreal",
        prompt: str = "",
        strength: float = 0.42,
        controlnet_scale: float = 0.78,
        steps: int = 12,
        guidance_scale: float = 1.8,
        color_match: float = 0.45,
        seed: int = 42,
        seamless: bool = False,
        cancel_event: threading.Event | None = None,
        on_tile_progress: Callable[[int, int], None] | None = None,
    ) -> tuple[Image.Image, str]:
        if cancel_event is not None and cancel_event.is_set():
            raise RuntimeError("Обработка отменена")
        meta = _MODELS_BY_ID[model_id]
        proc = self._ensure_neural_worker(model_id, cancel_event=cancel_event)
        if proc.stdin is None or proc.stdout is None:
            raise RuntimeError("Не удалось открыть каналы обмена с Neural Render worker")

        UPSCALE_PREVIEW_DIR.mkdir(parents=True, exist_ok=True)
        token = uuid.uuid4().hex[:10]
        src_tmp = UPSCALE_PREVIEW_DIR / f".nf_in_{token}.png"
        dst_tmp = UPSCALE_PREVIEW_DIR / f".nf_out_{token}.png"
        try:
            rgb_pil.save(src_tmp, format="PNG", compress_level=1)
            if cancel_event is not None and cancel_event.is_set():
                raise RuntimeError("Обработка отменена")
            payload = {
                "cmd": "enhance",
                "base_dir": str((UPSCALE_MODELS_DIR / meta["base_dir"]).resolve()),
                "controlnet_dir": str((UPSCALE_MODELS_DIR / meta["controlnet_dir"]).resolve()),
                "vae_dir": str((UPSCALE_MODELS_DIR / meta["vae_dir"]).resolve()),
                "device": device,
                "src_path": str(src_tmp.resolve()),
                "dst_path": str(dst_tmp.resolve()),
                "style": str(style or "photoreal"),
                "prompt": str(prompt or ""),
                "strength": float(strength),
                "controlnet_scale": float(controlnet_scale),
                "steps": int(steps),
                "guidance_scale": float(guidance_scale),
                "color_match": float(color_match),
                "seed": int(seed),
                "seamless": bool(seamless),
            }
            proc.stdin.write(json.dumps(payload, ensure_ascii=True) + "\n")
            proc.stdin.flush()

            provider_label = "CUDAExecutionProvider"
            while True:
                if cancel_event is not None and cancel_event.is_set():
                    self._stop_neural_worker(force_fast=True)
                    raise RuntimeError("Обработка отменена")
                line = proc.stdout.readline()
                if not line:
                    self._stop_neural_worker(force_fast=True)
                    if cancel_event is not None and cancel_event.is_set():
                        raise RuntimeError("Обработка отменена")
                    raise RuntimeError("Neural Render worker завершился неожиданно")
                try:
                    msg = json.loads(line)
                except Exception:
                    continue
                ev = msg.get("event")
                if ev == "tile":
                    if on_tile_progress is not None:
                        on_tile_progress(int(msg.get("done") or 1), int(msg.get("total") or 1))
                elif ev == "done":
                    if not msg.get("ok"):
                        err_msg = str(msg.get("error") or "Ошибка Neural Render")
                        if "out of memory" in err_msg.lower() or "cuda" in err_msg.lower():
                            self._stop_neural_worker(force_fast=True)
                        raise RuntimeError(err_msg)
                    provider_label = str(msg.get("provider") or provider_label)
                    break

            with Image.open(dst_tmp) as out_im:
                out_pil = out_im.convert("RGB")
                out_pil.load()
            return out_pil, provider_label
        finally:
            for p in (src_tmp, dst_tmp):
                if p.exists():
                    try:
                        p.unlink(missing_ok=True)
                    except OSError:
                        pass

    # ------------------------------------------------------------------
    # Inspection (Files & Folders)
    # ------------------------------------------------------------------
    def inspect_images(self, paths: list[str]) -> dict[str, Any]:
        items: list[dict[str, Any]] = []
        viewer = getattr(self._api, "_viewer", None)
        for raw in paths or []:
            raw_str = str(raw or "").strip()
            if not raw_str or is_unc_path(raw_str):
                continue
            p = Path(raw_str)
            if not p.is_file() or p.suffix.lower() not in IMAGE_EXTENSIONS:
                continue
            try:
                meta = probe_image_metadata(p)
            except Exception:
                continue
            is_hdr = str(meta.get("format") or "").upper() in ("EXR", "HDR")
            item = {
                "path": str(p.resolve()),
                "name": p.name,
                "width": int(meta.get("width") or 0),
                "height": int(meta.get("height") or 0),
                "format": str(meta.get("format") or p.suffix.lstrip(".").upper()),
                "size_bytes": int(meta.get("size_bytes") or 0),
                "size_label": str(meta.get("size_label") or ""),
                "has_alpha": bool(meta.get("has_alpha", False)),
                "is_hdr": is_hdr,
                "preview_url": viewer.build_image_url(p, max_side=1600) if viewer else "",
                "thumb_url": viewer.build_image_url(p, max_side=180) if viewer else "",
            }
            items.append(item)
        if not items:
            return {"ok": False, "error": "Не найдено поддерживаемых изображений"}
        return {"ok": True, "items": items}

    def inspect_folder(self, folder_path: str) -> dict[str, Any]:
        raw_dir = str(folder_path or "").strip()
        if not raw_dir:
            return {"ok": False, "error": "Папка не указана"}
        if is_unc_path(raw_dir):
            return {"ok": False, "error": "Сетевые UNC-пути не поддерживаются"}
        d = Path(raw_dir)
        if not d.is_dir():
            return {"ok": False, "error": "Папка не найдена"}
        found: list[str] = []
        try:
            for child in sorted(d.iterdir(), key=lambda x: x.name.lower()):
                if child.is_file() and child.suffix.lower() in IMAGE_EXTENSIONS:
                    found.append(str(child))
                if len(found) >= 500:
                    break
        except OSError as exc:
            return {"ok": False, "error": f"Не удалось прочитать папку: {exc}"}
        return self.inspect_images(found)

    # ------------------------------------------------------------------
    # Batch Upscaling
    # ------------------------------------------------------------------
    def start_batch(self, files: list[str], options: dict[str, Any]) -> dict[str, Any]:
        clean_files = [str(f).strip() for f in (files or []) if str(f).strip()]
        if not clean_files or not any(Path(f).is_file() for f in clean_files):
            return {"ok": False, "error": "Добавь хотя бы одно существующее изображение в очередь"}

        opts = dict(options or {})
        model_id = str(opts.get("model_id") or "kandinsky_sr2_w4a8").strip()
        meta = _MODELS_BY_ID.get(model_id)
        if not meta:
            return {"ok": False, "error": "Выбери модель апскейла"}
        is_kandinsky = meta.get("engine") == "kandinsky"
        is_neural = meta.get("engine") == "neural_sdxl"
        m_ok, _ = self._file_installed(meta)
        if not m_ok:
            return {"ok": False, "error": f"Модель {meta['name']} ещё не скачана"}

        face_restore = str(opts.get("face_restore") or "none").strip().lower()
        face_meta = FACE_RESTORE_BY_ID.get(face_restore)
        if face_restore not in ("", "none"):
            if not face_meta:
                return {"ok": False, "error": "Выбрана неизвестная модель восстановления лиц"}
            fm_ok, _ = self._file_installed(face_meta)
            det_ok, _ = self._file_installed(FACE_DETECTOR_META)
            if not (fm_ok and det_ok):
                return {"ok": False, "error": f"Модель {face_meta['name']} ещё не скачана"}

        try:
            face_strength = max(0.1, min(1.0, float(opts.get("face_strength", 0.85))))
            face_fidelity = max(0.0, min(1.0, float(opts.get("face_fidelity", 0.55))))
            exact_side = max(64, min(16384, int(round(float(opts.get("exact_side") or 2048)))))
            quality = max(10, min(100, int(round(float(opts.get("quality") or 95)))))
            overlap = max(8, min(64, int(round(float(opts.get("overlap") or 24)))))
            creativity = max(0, min(8, int(round(float(opts.get("creativity") if opts.get("creativity") is not None else 4)))))
            kandinsky_overlap = max(0.0, min(0.5, float(opts.get("kandinsky_overlap") if opts.get("kandinsky_overlap") is not None else 0.25)))
            filter_strength = max(0.15, min(0.85, float(opts.get("filter_strength") if opts.get("filter_strength") is not None else 0.42)))
            filter_controlnet = max(0.25, min(1.0, float(opts.get("filter_controlnet") if opts.get("filter_controlnet") is not None else 0.78)))
            filter_steps = max(6, min(30, int(round(float(opts.get("filter_steps") if opts.get("filter_steps") is not None else 12)))))
            filter_guidance = max(1.0, min(5.0, float(opts.get("filter_guidance") if opts.get("filter_guidance") is not None else 1.8)))
            filter_color_match = max(0.0, min(1.0, float(opts.get("filter_color_match") if opts.get("filter_color_match") is not None else 0.45)))
            filter_seed = abs(int(round(float(opts.get("filter_seed") if opts.get("filter_seed") is not None else 42)))) % 2147483647
        except (TypeError, ValueError):
            return {"ok": False, "error": "Некорректные числовые параметры апскейла"}
        filter_style = str(opts.get("filter_style") or "photoreal").strip().lower()
        filter_prompt = str(opts.get("filter_prompt") or "").strip()[:300]

        device = str(opts.get("device") or "auto").strip().lower()
        render_busy = bool(self._api.get_render_status().get("running"))
        if render_busy and device in ("auto", "gpu"):
            return {
                "ok": False,
                "render_busy": True,
                "error": "Сейчас идёт рендер Blender. Запусти апскейл на CPU или дождись окончания рендера.",
            }

        scale_mode = str(opts.get("scale_mode") or f"{meta['scale']}x").strip().lower()
        seamless = bool(opts.get("seamless", False))
        preserve_alpha = bool(opts.get("preserve_alpha", True))
        out_format = str(opts.get("format") or "source").strip().upper()
        suffix = sanitize_filename(str(opts.get("suffix") or f"_{meta['scale']}x")).strip() or f"_{meta['scale']}x"
        out_mode = str(opts.get("output_mode") or "same_dir").strip().lower()
        is_manual_save = out_mode == "manual"
        custom_dir = str(opts.get("output_dir") or "").strip()
        if out_mode == "custom_dir" and not custom_dir:
            return {"ok": False, "error": "Выбери папку для сохранения результатов"}
        raw_tile = opts.get("tile_size")
        if raw_tile not in (None, "", "auto", 0, "0"):
            try:
                int(raw_tile)
            except (TypeError, ValueError):
                return {"ok": False, "error": "Некорректный размер тайла"}

        self._cancel_idle_timer()
        with self._lock:
            if self._batch_running:
                return {"ok": False, "error": "Апскейл уже выполняется"}
            self._batch_running = True
            self._batch_cancel.clear()

        def _worker() -> None:
            t_start = time.monotonic()
            results: list[dict[str, Any]] = []
            completed = 0
            failed = 0
            last_out_dir = "" if is_manual_save else (custom_dir if (out_mode == "custom_dir" and custom_dir) else "")
            viewer = getattr(self._api, "_viewer", None)
            try:
                with self._infer_lock:
                    model_scale = int(meta["scale"])
                    k_pipe = None
                    run_tile = None
                    tile_size = 1024
                    eff_overlap = overlap
                    hw = self.get_hardware_info()
                    ort_gpu_provider = str(hw.get("gpu_provider") or "")
                    if is_kandinsky:
                        self._ensure_kandinsky_worker(model_id, cancel_event=self._batch_cancel)
                        is_gpu = device != "cpu" and bool(hw.get("gpu_available"))
                        active_provider = "CUDAExecutionProvider" if is_gpu else "CPUExecutionProvider"
                        tile_size = 1024
                    elif is_neural:
                        self._ensure_neural_worker(model_id, cancel_event=self._batch_cancel)
                        is_gpu = device != "cpu" and bool(hw.get("gpu_available"))
                        active_provider = "CUDAExecutionProvider" if is_gpu else "CPUExecutionProvider"
                        tile_size = 1088
                    else:
                        sess, active_provider = self._ensure_session(model_id, device)
                        run_tile = self._make_session_runner(sess, model_scale)
                        is_gpu = active_provider != "CPUExecutionProvider"
                        if raw_tile in (None, "", "auto", 0, "0"):
                            tile_size = 512 if is_gpu else 256
                        else:
                            tile_size = max(128, min(1024, int(raw_tile)))
                        inp_shape = list(sess.get_inputs()[0].shape or [])
                        fixed_dims = [
                            d for d in inp_shape[2:4] if isinstance(d, int) and d > 0
                        ] if len(inp_shape) == 4 else []
                        if fixed_dims:
                            tile_size = min(tile_size, min(fixed_dims))
                            eff_overlap = min(eff_overlap, max(8, tile_size // 4))
                    if is_kandinsky or is_neural:
                        use_face_gpu = device != "cpu" and bool(ort_gpu_provider)
                        face_providers = [ort_gpu_provider, "CPUExecutionProvider"] if use_face_gpu else ["CPUExecutionProvider"]
                        face_dev = ort_gpu_provider if use_face_gpu else "cpu"
                    else:
                        face_providers = [active_provider, "CPUExecutionProvider"] if is_gpu else ["CPUExecutionProvider"]
                        face_dev = active_provider if is_gpu else "cpu"

                    total_files = len(clean_files)
                    for idx, src_str in enumerate(clean_files):
                        if self._batch_cancel.is_set():
                            break
                        src_path = Path(src_str)
                        self._api._emit(
                            "upscaler_progress",
                            {
                                "file_index": idx,
                                "file_path": src_str,
                                "file_status": "processing",
                                "done_files": idx,
                                "total_files": total_files,
                                "done_tiles": 0,
                                "total_tiles": 0,
                                "percent": int(round((idx / total_files) * 100)),
                                "eta_sec": None,
                                "message": f"Файл {idx + 1}/{total_files}: {src_path.name}",
                                "provider": active_provider,
                            },
                            target="main",
                        )
                        try:
                            if not src_path.is_file():
                                raise FileNotFoundError(f"Файл не найден: {src_path.name}")
                            pil_img, _pmeta = load_image_pil(src_path, tone_map="reinhard")
                            src_w, src_h = pil_img.size
                            has_alpha = pil_img.mode in ("RGBA", "LA", "PA")
                            if has_alpha:
                                rgba = pil_img.convert("RGBA")
                                if preserve_alpha:
                                    rgba_arr = np.asarray(rgba, dtype=np.float32) / 255.0
                                    rgb_f = rgba_arr[:, :, :3]
                                    alpha_u8 = np.asarray(rgba.split()[-1], dtype=np.uint8)
                                    rgb_f = clean_transparent_rgb_edges(rgb_f, alpha_u8, iterations=4)
                                    src_rgb_pil = Image.alpha_composite(
                                        Image.new("RGBA", rgba.size, (255, 255, 255, 255)), rgba
                                    ).convert("RGB")
                                else:
                                    flat_rgb = Image.alpha_composite(
                                        Image.new("RGBA", rgba.size, (255, 255, 255, 255)), rgba
                                    ).convert("RGB")
                                    src_rgb_pil = flat_rgb
                                    rgb_f = np.asarray(flat_rgb, dtype=np.float32) / 255.0
                                    alpha_u8 = None
                            else:
                                src_rgb_pil = pil_img if pil_img.mode == "RGB" else pil_img.convert("RGB")
                                rgb_f = np.asarray(src_rgb_pil, dtype=np.float32) / 255.0
                                alpha_u8 = None

                            def _on_tile(done_t: int, tot_t: int) -> None:
                                file_frac = (done_t / max(1, tot_t))
                                overall_frac = (idx + file_frac) / total_files
                                elapsed = time.monotonic() - t_start
                                eta = (elapsed / overall_frac - elapsed) if overall_frac > 0.03 else None
                                self._api._emit(
                                    "upscaler_progress",
                                    {
                                        "file_index": idx,
                                        "file_path": src_str,
                                        "file_status": "processing",
                                        "done_files": idx,
                                        "total_files": total_files,
                                        "done_tiles": done_t,
                                        "total_tiles": tot_t,
                                        "percent": min(99, int(round(overall_frac * 100))),
                                        "eta_sec": round(eta, 1) if eta is not None else None,
                                        "message": f"Файл {idx + 1}/{total_files} · Тайл {done_t}/{tot_t}",
                                        "provider": active_provider,
                                    },
                                    target="main",
                                )

                            if is_neural:
                                target_w, target_h = compute_upscale_target_size(
                                    src_w,
                                    src_h,
                                    model_scale=1,
                                    scale_mode="1x",
                                    exact_side=exact_side,
                                )
                                rgb_in_pil = Image.fromarray(
                                    np.clip(np.rint(rgb_f * 255.0), 0, 255).astype(np.uint8),
                                    mode="RGB",
                                )
                                out_img, active_provider = self._run_neural_filter_pil(
                                    model_id,
                                    rgb_in_pil,
                                    device=device,
                                    style=filter_style,
                                    prompt=filter_prompt,
                                    strength=filter_strength,
                                    controlnet_scale=filter_controlnet,
                                    steps=filter_steps,
                                    guidance_scale=filter_guidance,
                                    color_match=filter_color_match,
                                    seed=filter_seed,
                                    seamless=seamless,
                                    cancel_event=self._batch_cancel,
                                    on_tile_progress=_on_tile,
                                )
                                if out_img.size != (target_w, target_h):
                                    out_img = out_img.resize((target_w, target_h), Image.Resampling.LANCZOS)
                            elif is_kandinsky:
                                target_w, target_h = compute_upscale_target_size(
                                    src_w,
                                    src_h,
                                    model_scale=model_scale,
                                    scale_mode=scale_mode,
                                    exact_side=exact_side,
                                )
                                if scale_mode == "1x":
                                    k_factor = 1
                                elif scale_mode == "2x":
                                    k_factor = 2
                                elif scale_mode == "4x":
                                    k_factor = 4
                                else:
                                    # exact mode: pick minimal sufficient native factor
                                    ratio = max(target_w / max(1, src_w), target_h / max(1, src_h))
                                    k_factor = 1 if ratio <= 1.15 else (2 if ratio <= 2.15 else 4)
                                rgb_in_pil = Image.fromarray(
                                    np.clip(np.rint(rgb_f * 255.0), 0, 255).astype(np.uint8),
                                    mode="RGB",
                                )
                                out_img, active_provider = self._run_kandinsky_pil(
                                    model_id,
                                    rgb_in_pil,
                                    device=device,
                                    upscale_factor=k_factor,
                                    creativity=creativity,
                                    tile_size=tile_size,
                                    overlap=kandinsky_overlap,
                                    seamless=seamless,
                                    cancel_event=self._batch_cancel,
                                    on_tile_progress=_on_tile,
                                )
                                if out_img.size != (target_w, target_h):
                                    out_img = out_img.resize((target_w, target_h), Image.Resampling.LANCZOS)
                            else:
                                # P2-23: Automatic GPU OOM recovery (halve tile_size down to 128, then fallback to CPU)
                                cur_tile = tile_size
                                cur_ov = eff_overlap
                                while True:
                                    try:
                                        up_rgb = upscale_rgb_tiled(
                                            rgb_f,
                                            run_tile,
                                            scale=model_scale,
                                            tile_size=cur_tile,
                                            overlap=cur_ov,
                                            seamless=seamless,
                                            cancel_event=self._batch_cancel,
                                            on_tile_progress=_on_tile,
                                        )
                                        break
                                    except Exception as infer_exc:
                                        if self._batch_cancel.is_set():
                                            raise
                                        low_err = str(infer_exc).lower()
                                        is_oom = any(
                                            k in low_err
                                            for k in ("out of memory", "failed to allocate", "cuda_error_out_of_memory", "bfc_arena", "alloc")
                                        )
                                        if not is_oom:
                                            raise
                                        if is_gpu and cur_tile > 128:
                                            cur_tile = max(128, cur_tile // 2)
                                            cur_ov = min(cur_ov, max(8, cur_tile // 4))
                                            tile_size = cur_tile
                                            eff_overlap = cur_ov
                                            gc.collect()
                                            continue
                                        if is_gpu:
                                            # Unload GPU sessions and fall back to CPUExecutionProvider
                                            self._face_restorer.unload()
                                            with self._lock:
                                                old_s = self._session
                                                self._session = None
                                                self._session_key = None
                                                self._actual_provider = None
                                            del old_s
                                            gc.collect()
                                            sess, active_provider = self._ensure_session(model_id, "cpu")
                                            run_tile = self._make_session_runner(sess, model_scale)
                                            is_gpu = False
                                            face_providers = ["CPUExecutionProvider"]
                                            face_dev = "cpu"
                                            cur_tile = min(cur_tile, 256)
                                            cur_ov = min(cur_ov, max(8, cur_tile // 4))
                                            tile_size = cur_tile
                                            eff_overlap = cur_ov
                                            continue
                                        raise

                                up_u8 = np.clip(np.rint(up_rgb * 255.0), 0, 255).astype(np.uint8)
                                del up_rgb
                                out_img = Image.fromarray(up_u8, mode="RGB")
                                del up_u8

                                target_w, target_h = compute_upscale_target_size(
                                    src_w,
                                    src_h,
                                    model_scale=model_scale,
                                    scale_mode=scale_mode,
                                    exact_side=exact_side,
                                )
                                if out_img.size != (target_w, target_h):
                                    out_img = out_img.resize((target_w, target_h), Image.Resampling.LANCZOS)

                            faces_restored = 0
                            if face_meta is not None:
                                # Free PyTorch CUDA worker VRAM before loading ONNX FaceRestorer to avoid dual-runtime OOM
                                if is_kandinsky:
                                    self._stop_kandinsky_worker()
                                elif is_neural:
                                    self._stop_neural_worker()
                                self._api._emit(
                                    "upscaler_progress",
                                    {
                                        "file_index": idx,
                                        "file_path": src_str,
                                        "file_status": "processing",
                                        "done_files": idx,
                                        "total_files": total_files,
                                        "done_tiles": 1,
                                        "total_tiles": 1,
                                        "percent": min(99, int(round(((idx + 0.92) / total_files) * 100))),
                                        "message": f"Файл {idx + 1}/{total_files} · Восстановление лиц ({face_meta['name']})...",
                                        "provider": active_provider,
                                    },
                                    target="main",
                                )
                                out_img, faces_restored = self._face_restorer.restore_faces(
                                    src_rgb_pil,
                                    out_img,
                                    model_id=face_restore,
                                    fidelity=face_fidelity,
                                    strength=face_strength,
                                    providers=face_providers,
                                    resolved_dev=face_dev,
                                    cancel_event=self._batch_cancel,
                                )

                            if preserve_alpha and alpha_u8 is not None:
                                alpha_pil = Image.fromarray(alpha_u8, mode="L").resize(
                                    (target_w, target_h), Image.Resampling.LANCZOS
                                )
                                out_img = out_img.convert("RGBA")
                                out_img.putalpha(alpha_pil)

                            # Determine output format & path
                            if out_format == "SOURCE":
                                src_ext = src_path.suffix.lower()
                                eff_fmt = src_ext.lstrip(".").upper() if src_ext in _WRITABLE_SOURCE_EXTS else "PNG"
                                if eff_fmt == "JPG":
                                    eff_fmt = "JPEG"
                                elif eff_fmt == "TIF":
                                    eff_fmt = "TIFF"
                            else:
                                eff_fmt = out_format

                            ext = _format_ext(eff_fmt)
                            suggested_name = f"{src_path.stem}{suffix}{ext}"
                            if is_manual_save:
                                UPSCALE_PREVIEW_DIR.mkdir(parents=True, exist_ok=True)
                                safe_stem = sanitize_filename(f"{src_path.stem}{suffix}")[:80] or "upscaled"
                                out_path = UPSCALE_PREVIEW_DIR / f"up_{uuid.uuid4().hex[:10]}_{safe_stem}{ext}"
                            else:
                                out_dir = Path(custom_dir) if (out_mode == "custom_dir" and custom_dir) else src_path.parent
                                out_dir.mkdir(parents=True, exist_ok=True)
                                last_out_dir = str(out_dir)
                                out_path = out_dir / suggested_name
                                n = 2
                                while out_path.exists():
                                    out_path = out_dir / f"{src_path.stem}{suffix}_{n}{ext}"
                                    n += 1

                            _save_pil_image(out_img, out_path, eff_fmt, quality=quality)
                            out_resolved = str(out_path.resolve())
                            if is_manual_save:
                                with self._lock:
                                    self._staged_files[self._norm_key(out_resolved)] = {
                                        "path": out_resolved,
                                        "src_path": src_str,
                                        "suggested_name": suggested_name,
                                        "default_dir": str(src_path.parent),
                                        "format": eff_fmt,
                                        "ext": ext,
                                        "quality": quality,
                                    }
                            out_size = out_path.stat().st_size if out_path.is_file() else 0
                            out_preview_url = viewer.build_image_url(out_path, max_side=1600) if viewer else ""
                            completed += 1
                            entry = {
                                "ok": True,
                                "src_path": src_str,
                                "output_path": out_resolved,
                                "suggested_name": suggested_name,
                                "manual_save": is_manual_save,
                                "saved": not is_manual_save,
                                "width": target_w,
                                "height": target_h,
                                "size_label": format_file_size(out_size),
                                "out_preview_url": out_preview_url,
                                "faces_restored": faces_restored,
                            }
                            results.append(entry)
                            face_note = f" (лиц: {faces_restored})" if faces_restored > 0 else ""
                            done_msg = (
                                f"Предпросмотр готов {idx + 1}/{total_files}: {src_path.name}{face_note}"
                                if is_manual_save
                                else f"Готово {idx + 1}/{total_files}: {out_path.name}{face_note}"
                            )
                            self._api._emit(
                                "upscaler_progress",
                                {
                                    "file_index": idx,
                                    "file_path": src_str,
                                    "file_status": "done",
                                    "done_files": idx + 1,
                                    "total_files": total_files,
                                    "done_tiles": 1,
                                    "total_tiles": 1,
                                    "percent": int(round(((idx + 1) / total_files) * 100)),
                                    "output_path": out_resolved,
                                    "suggested_name": suggested_name,
                                    "manual_save": is_manual_save,
                                    "saved": not is_manual_save,
                                    "out_width": target_w,
                                    "out_height": target_h,
                                    "size_label": format_file_size(out_size),
                                    "out_preview_url": out_preview_url,
                                    "faces_restored": faces_restored,
                                    "message": done_msg,
                                    "provider": active_provider,
                                },
                                target="main",
                            )
                        except Exception as exc:
                            if self._batch_cancel.is_set():
                                break
                            failed += 1
                            results.append({"ok": False, "src_path": src_str, "error": str(exc)})
                            self._api._emit(
                                "upscaler_progress",
                                {
                                    "file_index": idx,
                                    "file_path": src_str,
                                    "file_status": "error",
                                    "done_files": idx + 1,
                                    "total_files": total_files,
                                    "percent": int(round(((idx + 1) / total_files) * 100)),
                                    "error": str(exc),
                                    "message": f"Ошибка ({src_path.name}): {exc}",
                                },
                                target="main",
                            )

                cancelled = self._batch_cancel.is_set()
                elapsed_batch = round(time.monotonic() - t_start, 2)
                with self._lock:
                    self._batch_running = False
                self._api._emit(
                    "upscaler_done",
                    {
                        "ok": not cancelled and failed == 0,
                        "cancelled": cancelled,
                        "completed": completed,
                        "failed": failed,
                        "manual_save": is_manual_save,
                        "output_dir": "" if is_manual_save else last_out_dir,
                        "elapsed": elapsed_batch,
                        "results": results,
                    },
                    target="main",
                )
            except Exception as exc:
                with self._lock:
                    self._batch_running = False
                self._api._emit(
                    "upscaler_done",
                    {
                        "ok": False,
                        "cancelled": self._batch_cancel.is_set(),
                        "completed": completed,
                        "failed": max(1, failed),
                        "manual_save": is_manual_save,
                        "output_dir": "" if is_manual_save else last_out_dir,
                        "elapsed": round(time.monotonic() - t_start, 2),
                        "results": results,
                        "error": str(exc),
                    },
                    target="main",
                )
            finally:
                if completed > 0:
                    stats_svc = getattr(self._api, "_stats", None)
                    if stats_svc is not None:
                        try:
                            total_mp = sum(
                                (int(r.get("width") or 0) * int(r.get("height") or 0)) / 1_000_000.0
                                for r in results
                                if r.get("ok")
                            )
                            total_faces = sum(
                                int(r.get("faces_restored") or 0)
                                for r in results
                                if r.get("ok")
                            )
                            stats_svc.record_upscaler_batch(
                                completed,
                                megapixels=total_mp,
                                faces_restored=total_faces,
                                elapsed_sec=round(time.monotonic() - t_start, 2),
                            )
                        except Exception:
                            pass
                with self._lock:
                    self._batch_running = False
                self._schedule_idle_unload()

        try:
            threading.Thread(target=_worker, daemon=True, name="MultiTool-UpscaleWorker").start()
        except Exception as exc:
            with self._lock:
                self._batch_running = False
            return {"ok": False, "error": f"Не удалось запустить поток апскейла: {exc}"}
        return {"ok": True}

    def cancel_batch(self) -> dict[str, Any]:
        self._batch_cancel.set()

        def _kill_workers() -> None:
            # Terminate subprocesses without closing TextIOWrapper streams owned by _worker thread
            self._stop_worker_proc("_kandinsky_proc", force_fast=True, close_streams=False)
            self._stop_worker_proc("_neural_proc", force_fast=True, close_streams=False)

        threading.Thread(target=_kill_workers, daemon=True, name="MultiTool-UpscaleCancel").start()
        return {"ok": True}

    # ------------------------------------------------------------------
    # External / Telegram Single-File Upscale API
    # ------------------------------------------------------------------
    def list_installed_upscale_models(self) -> list[dict[str, Any]]:
        hw = self.get_hardware_info()
        k_ready = bool(hw.get("kandinsky_runtime"))
        out: list[dict[str, Any]] = []
        for meta in UPSCALE_MODELS:
            eng = str(meta.get("engine") or "onnx")
            if eng == "neural_sdxl":
                continue
            if eng == "kandinsky" and not k_ready:
                continue
            installed, _ = self._file_installed(meta)
            if installed:
                out.append(dict(meta))
        return out

    def list_installed_face_models(self) -> list[dict[str, Any]]:
        det_ok, _ = self._file_installed(FACE_DETECTOR_META)
        if not det_ok:
            return []
        out: list[dict[str, Any]] = []
        for meta in FACE_RESTORE_MODELS:
            m_ok, _ = self._file_installed(meta)
            if m_ok:
                out.append(dict(meta))
        return out

    def resolve_available_upscale_model(
        self,
        preferred_id: str = "auto",
        *,
        prefer_onnx: bool = False,
        allow_fallback: bool = True,
    ) -> dict[str, Any] | None:
        installed = self.list_installed_upscale_models()
        if not installed:
            return None
        by_id = {m["id"]: m for m in installed}
        pref = str(preferred_id or "auto").strip()
        if pref and pref != "auto" and pref in by_id:
            chosen = by_id[pref]
            if not (prefer_onnx and chosen.get("engine") == "kandinsky"):
                return chosen
            # On CPU during render, prefer an installed ONNX model if available
            onnx_first = [m for m in installed if m.get("engine") == "onnx"]
            if onnx_first:
                return onnx_first[0]
            return chosen
        if pref and pref != "auto" and not allow_fallback:
            return None
        priority = (
            ("4x_ultrasharp", "realesrgan_x4_anime", "kandinsky_sr2_w4a8")
            if prefer_onnx
            else ("kandinsky_sr2_w4a8", "4x_ultrasharp", "realesrgan_x4_anime")
        )
        for mid in priority:
            if mid in by_id:
                return by_id[mid]
        return installed[0]

    def upscale_external_file(
        self,
        src_path: str | Path,
        dest_dir: str | Path,
        *,
        output_stem: str = "",
        model_id: str = "auto",
        scale_mode: str = "4x",
        exact_side: int = 2048,
        out_format: str = "PNG",
        quality: int = 95,
        face_restore: str = "none",
        face_strength: float = 0.85,
        face_fidelity: float = 0.55,
        device: str = "auto",
        creativity: int = 4,
        kandinsky_overlap: float = 0.25,
        seamless: bool = False,
        preserve_alpha: bool = True,
        max_output_bytes: int = 0,
        cancel_event: threading.Event | None = None,
        on_progress: Callable[[int, int, str], None] | None = None,
    ) -> dict[str, Any]:
        """Synchronously upscale a single image file for external callers (e.g. Telegram bot)."""
        src = Path(src_path)
        if not src.is_file():
            return {"ok": False, "error": f"Файл не найден: {src.name}"}

        dev = str(device or "auto").strip().lower()
        if dev not in ("auto", "gpu", "cpu"):
            dev = "auto"

        prefer_onnx = dev == "cpu"
        meta = self.resolve_available_upscale_model(
            model_id,
            prefer_onnx=prefer_onnx,
            allow_fallback=(str(model_id or "auto").strip() == "auto" or prefer_onnx),
        )
        if meta is None:
            req = _MODELS_BY_ID.get(str(model_id or "").strip())
            if req:
                return {
                    "ok": False,
                    "error": f"Модель {req['name']} не установлена. Скачай её во вкладке «Апскейл» на ПК.",
                }
            return {
                "ok": False,
                "error": "На ПК не скачана ни одна модель апскейла. Открой вкладку «Апскейл» и скачай модель.",
            }

        eff_model_id = str(meta["id"])
        is_kandinsky = meta.get("engine") == "kandinsky"
        model_scale = int(meta.get("scale") or 4)
        sc_mode = str(scale_mode or "4x").strip().lower()
        if sc_mode not in ("1x", "2x", "4x", "exact"):
            sc_mode = "4x"
        if sc_mode == "1x" and not is_kandinsky:
            sc_mode = "2x"

        face_req = str(face_restore or "none").strip().lower()
        face_meta: dict[str, Any] | None = None
        if face_req == "auto":
            inst_faces = self.list_installed_face_models()
            face_meta = inst_faces[0] if inst_faces else None
            face_req = str(face_meta["id"]) if face_meta else "none"
        elif face_req not in ("", "none"):
            cand = FACE_RESTORE_BY_ID.get(face_req)
            if cand is not None:
                fm_ok, _ = self._file_installed(cand)
                det_ok, _ = self._file_installed(FACE_DETECTOR_META)
                if fm_ok and det_ok:
                    face_meta = cand
                else:
                    return {
                        "ok": False,
                        "error": f"Модель восстановления лиц {cand['name']} не скачана на ПК.",
                    }

        fmt_upper = str(out_format or "PNG").strip().upper()
        if fmt_upper == "JPG":
            fmt_upper = "JPEG"
        if fmt_upper not in ("PNG", "JPEG", "WEBP"):
            fmt_upper = "PNG"
        qual = max(10, min(100, int(quality or 95)))
        f_strength = max(0.1, min(1.0, float(face_strength)))
        f_fidelity = max(0.0, min(1.0, float(face_fidelity)))
        k_creativity = max(0, min(8, int(creativity)))
        k_ov = max(0.0, min(0.5, float(kandinsky_overlap)))

        self._cancel_idle_timer()
        t_start = time.monotonic()
        completed_ok = False
        target_w = 0
        target_h = 0
        faces_restored = 0
        try:
            with self._infer_lock:
                if cancel_event is not None and cancel_event.is_set():
                    return {"ok": False, "error": "Апскейл отменён"}

                pil_img, _pmeta = load_image_pil(src, tone_map="reinhard")
                src_w, src_h = pil_img.size
                has_alpha = pil_img.mode in ("RGBA", "LA", "PA")
                if has_alpha:
                    rgba = pil_img.convert("RGBA")
                    if preserve_alpha:
                        rgba_arr = np.asarray(rgba, dtype=np.float32) / 255.0
                        rgb_f = rgba_arr[:, :, :3]
                        alpha_u8 = np.asarray(rgba.split()[-1], dtype=np.uint8)
                        rgb_f = clean_transparent_rgb_edges(rgb_f, alpha_u8, iterations=4)
                        src_rgb_pil = Image.alpha_composite(
                            Image.new("RGBA", rgba.size, (255, 255, 255, 255)), rgba
                        ).convert("RGB")
                    else:
                        flat_rgb = Image.alpha_composite(
                            Image.new("RGBA", rgba.size, (255, 255, 255, 255)), rgba
                        ).convert("RGB")
                        src_rgb_pil = flat_rgb
                        rgb_f = np.asarray(flat_rgb, dtype=np.float32) / 255.0
                        alpha_u8 = None
                else:
                    src_rgb_pil = pil_img if pil_img.mode == "RGB" else pil_img.convert("RGB")
                    rgb_f = np.asarray(src_rgb_pil, dtype=np.float32) / 255.0
                    alpha_u8 = None

                def _on_tile(done_t: int, tot_t: int) -> None:
                    if on_progress is not None:
                        try:
                            on_progress(done_t, tot_t, f"Тайл {done_t}/{tot_t}")
                        except Exception:
                            pass

                target_w, target_h = compute_upscale_target_size(
                    src_w,
                    src_h,
                    model_scale=model_scale,
                    scale_mode=sc_mode,
                    exact_side=exact_side,
                )

                if is_kandinsky:
                    self._ensure_kandinsky_worker(eff_model_id)
                    hw = self.get_hardware_info()
                    is_gpu = dev != "cpu" and bool(hw.get("gpu_available"))
                    active_provider = "CUDAExecutionProvider" if is_gpu else "CPUExecutionProvider"
                    if sc_mode == "1x":
                        k_factor = 1
                    elif sc_mode == "2x":
                        k_factor = 2
                    elif sc_mode == "4x":
                        k_factor = 4
                    else:
                        ratio = max(target_w / max(1, src_w), target_h / max(1, src_h))
                        k_factor = 1 if ratio <= 1.15 else (2 if ratio <= 2.15 else 4)
                    rgb_in_pil = Image.fromarray(
                        np.clip(np.rint(rgb_f * 255.0), 0, 255).astype(np.uint8),
                        mode="RGB",
                    )
                    out_img, active_provider = self._run_kandinsky_pil(
                        eff_model_id,
                        rgb_in_pil,
                        device=dev,
                        upscale_factor=k_factor,
                        creativity=k_creativity,
                        tile_size=1024,
                        overlap=k_ov,
                        seamless=seamless,
                        cancel_event=cancel_event,
                        on_tile_progress=_on_tile,
                    )
                    if out_img.size != (target_w, target_h):
                        out_img = out_img.resize((target_w, target_h), Image.Resampling.LANCZOS)
                else:
                    sess, active_provider = self._ensure_session(eff_model_id, dev)
                    run_tile = self._make_session_runner(sess, model_scale)
                    is_gpu = active_provider != "CPUExecutionProvider"
                    tile_size = 512 if is_gpu else 256
                    eff_overlap = 24
                    inp_shape = list(sess.get_inputs()[0].shape or [])
                    fixed_dims = (
                        [d for d in inp_shape[2:4] if isinstance(d, int) and d > 0]
                        if len(inp_shape) == 4
                        else []
                    )
                    if fixed_dims:
                        tile_size = min(tile_size, min(fixed_dims))
                        eff_overlap = min(eff_overlap, max(8, tile_size // 4))
                    up_rgb = upscale_rgb_tiled(
                        rgb_f,
                        run_tile,
                        scale=model_scale,
                        tile_size=tile_size,
                        overlap=eff_overlap,
                        seamless=seamless,
                        cancel_event=cancel_event,
                        on_tile_progress=_on_tile,
                    )
                    up_u8 = np.clip(np.rint(up_rgb * 255.0), 0, 255).astype(np.uint8)
                    out_img = Image.fromarray(up_u8, mode="RGB")
                    if out_img.size != (target_w, target_h):
                        out_img = out_img.resize((target_w, target_h), Image.Resampling.LANCZOS)

                if face_meta is not None:
                    if is_kandinsky:
                        self._stop_kandinsky_worker()
                    if on_progress is not None:
                        try:
                            on_progress(1, 1, f"Восстановление лиц ({face_meta['name']})...")
                        except Exception:
                            pass
                    face_providers = (
                        [active_provider, "CPUExecutionProvider"]
                        if is_gpu
                        else ["CPUExecutionProvider"]
                    )
                    face_dev = active_provider if is_gpu else "cpu"
                    out_img, faces_restored = self._face_restorer.restore_faces(
                        src_rgb_pil,
                        out_img,
                        model_id=face_req,
                        fidelity=f_fidelity,
                        strength=f_strength,
                        providers=face_providers,
                        resolved_dev=face_dev,
                        cancel_event=cancel_event,
                    )

                if preserve_alpha and alpha_u8 is not None and fmt_upper != "JPEG":
                    alpha_pil = Image.fromarray(alpha_u8, mode="L").resize(
                        (target_w, target_h), Image.Resampling.LANCZOS
                    )
                    out_img = out_img.convert("RGBA")
                    out_img.putalpha(alpha_pil)

                out_dir = Path(dest_dir)
                out_dir.mkdir(parents=True, exist_ok=True)
                stem_clean = sanitize_filename(str(output_stem or src.stem))[:72] or "upscaled"
                scale_tag = sc_mode if sc_mode != "exact" else f"{exact_side}px"
                actual_fmt = fmt_upper
                ext = _format_ext(actual_fmt)
                out_path = out_dir / f"{stem_clean}_{scale_tag}{ext}"
                _save_pil_image(out_img, out_path, actual_fmt, quality=qual)

                fallback_note = ""
                out_size = out_path.stat().st_size if out_path.is_file() else 0
                if max_output_bytes > 0 and out_size > max_output_bytes:
                    # Re-encode into JPEG/WebP to fit Telegram Bot API 50 MB document limit
                    for cand_fmt, cand_q in (("JPEG", 95), ("JPEG", 88), ("WEBP", 88), ("JPEG", 78)):
                        if cand_fmt == actual_fmt and cand_q >= qual:
                            continue
                        cand_ext = _format_ext(cand_fmt)
                        cand_path = out_dir / f"{stem_clean}_{scale_tag}{cand_ext}"
                        _save_pil_image(out_img, cand_path, cand_fmt, quality=cand_q)
                        cand_size = cand_path.stat().st_size if cand_path.is_file() else 0
                        if cand_size <= max_output_bytes:
                            if cand_path != out_path and out_path.exists():
                                try:
                                    out_path.unlink(missing_ok=True)
                                except OSError:
                                    pass
                            fallback_note = (
                                f"{actual_fmt} превысил лимит Telegram, сохранён как {cand_fmt} {cand_q}%"
                            )
                            out_path = cand_path
                            actual_fmt = cand_fmt
                            out_size = cand_size
                            break
                        if cand_path != out_path and cand_path.exists():
                            try:
                                cand_path.unlink(missing_ok=True)
                            except OSError:
                                pass

                completed_ok = True
                elapsed = round(time.monotonic() - t_start, 2)
                return {
                    "ok": True,
                    "output_path": str(out_path.resolve()),
                    "filename": out_path.name,
                    "model_id": eff_model_id,
                    "model_name": str(meta["name"]),
                    "scale_mode": sc_mode,
                    "provider": active_provider,
                    "src_width": src_w,
                    "src_height": src_h,
                    "width": target_w,
                    "height": target_h,
                    "size_bytes": out_size,
                    "size_label": format_file_size(out_size),
                    "format": actual_fmt,
                    "fallback_note": fallback_note,
                    "faces_restored": faces_restored,
                    "elapsed": elapsed,
                }
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        finally:
            if completed_ok:
                stats_svc = getattr(self._api, "_stats", None)
                if stats_svc is not None:
                    try:
                        stats_svc.record_upscaler_batch(
                            1,
                            megapixels=(target_w * target_h) / 1_000_000.0,
                            faces_restored=faces_restored,
                            elapsed_sec=round(time.monotonic() - t_start, 2),
                        )
                    except Exception:
                        pass
            self._schedule_idle_unload()
