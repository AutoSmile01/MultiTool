"""Local AI Image Upscaler service: ONNX GPU/CPU tiled inference, seamless 3D texture mode, alpha preservation, and VRAM coordination."""
from __future__ import annotations

import gc
import hashlib
import math
import os
import shutil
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
from .converter_service import _format_ext, _save_pil_image
from .face_restorer import (
    FACE_DETECTOR_META,
    FACE_RESTORE_BY_ID,
    FACE_RESTORE_MODELS,
    FaceRestorer,
)

UPSCALE_MODELS: list[dict[str, Any]] = [
    {
        "id": "realesrgan_x4plus",
        "name": "RealESRGAN x4plus",
        "scale": 4,
        "tag": "Фото / JPEG",
        "desc": "Для обычных и сжатых фото (JPEG, мыло, шум). Мягкие градиенты и естественная кожа.",
        "best_for": "Фотографии, сжатые JPEG, портреты (в паре с восстановлением лиц)",
        "avoid_for": "",
        "filename": "RealESRGAN_x4plus.onnx",
        "url": "https://huggingface.co/notaneimu/onnx-image-models/resolve/main/RealESRGAN_x4plus.onnx",
        "sha256": "cd0ec097469c94c903e6f74d4f43f545683250ec0a54bc0c2ab1ff4c6364d8da",
        "min_bytes": 50_000_000,
        "size_mb": 64,
    },
    {
        "id": "nmkd_siax_4x",
        "name": "4x NMKD-Siax",
        "scale": 4,
        "tag": "Фото / Кино",
        "desc": "Натуральные фото, кинокадры и сканы: сохраняет естественное зерно и детали без пластика.",
        "best_for": "Кадры из фильмов, фото среднего качества, сканы, природные текстуры",
        "avoid_for": "",
        "filename": "4x_NMKD-Siax_200k.onnx",
        "url": "https://huggingface.co/yuvraj108c/ComfyUI-Upscaler-Onnx/resolve/main/4x_NMKD-Siax_200k.onnx",
        "sha256": "0e090d7dba554acc00b2c8fdf0524b9b8acd52de5daada4aba7f5c4ec50dcd78",
        "min_bytes": 60_000_000,
        "size_mb": 68,
    },
    {
        "id": "4x_ultrasharp",
        "name": "4x-UltraSharp",
        "scale": 4,
        "tag": "3D / Текстуры",
        "desc": "Чёткие 3D-рендеры, PBR-текстуры, архитектура и скриншоты. Не для мыльных фото с лицами.",
        "best_for": "Blender-рендеры, PBR-текстуры, архитектура, чёткие исходники",
        "avoid_for": "Не подходит для размытых JPEG-фото и мелких лиц (создаёт рваные контуры)",
        "filename": "4x-UltraSharp-fp32-opset17.onnx",
        "url": "https://huggingface.co/Kim2091/UltraSharp/resolve/main/ONNX/4x-UltraSharp-fp32-opset17.onnx",
        "sha256": "c83e0bf4fe1051ec7f2330614aa2edef0ad589d59c718934897a93459b180dd1",
        "min_bytes": 50_000_000,
        "size_mb": 64,
    },
    {
        "id": "realesrgan_x2plus",
        "name": "RealESRGAN x2plus",
        "scale": 2,
        "tag": "2x Мягкий",
        "desc": "Бережное 2x увеличение для уже неплохих фото, рендеров и секвенций без перешарпа.",
        "best_for": "Секвенции, 3D-рендеры, деликатное 2x увеличение хороших фото",
        "avoid_for": "",
        "filename": "2x-realesrgan-x2plus.onnx",
        "url": "https://huggingface.co/notaneimu/onnx-image-models/resolve/main/2x-realesrgan-x2plus.onnx",
        "sha256": "c4c0b7430ebb554f3939a720f9e8445fdeca3d15edb69979c7ace39b997f3483",
        "min_bytes": 50_000_000,
        "size_mb": 64,
    },
    {
        "id": "realesrgan_x4_anime",
        "name": "RealESRGAN x4 Art",
        "scale": 4,
        "tag": "Арт / UI / 2D",
        "desc": "Быстрая модель для стилизованного 3D, рисунков, иллюстраций, иконок и 2D-графики.",
        "best_for": "Иллюстрации, 2D-арт, иконки, UI, стилизованные рендеры",
        "avoid_for": "Не для реальных фотографий (делает картинку «мультяшной»)",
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

    blended = np.clip(out_acc / np.maximum(weight_acc, 1e-6), 0.0, 1.0)
    if wrap_pad > 0:
        crop = wrap_pad * sc
        blended = blended[crop : crop + src_h * sc, crop : crop + src_w * sc, :]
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
        self._idle_timer: threading.Timer | None = None
        self._batch_running = False
        self._batch_cancel = threading.Event()
        self._downloads: dict[str, threading.Event] = {}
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
        self.unload_if_idle()
        self._cleanup_preview_dir()

    def _cleanup_preview_dir(self) -> None:
        with self._lock:
            self._staged_files.clear()
        try:
            if UPSCALE_PREVIEW_DIR.is_dir():
                for child in UPSCALE_PREVIEW_DIR.iterdir():
                    if child.is_file():
                        try:
                            child.unlink(missing_ok=True)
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
        src = Path(info["path"])
        dest = Path(str(dest_path or "").strip())
        if not str(dest):
            return {"ok": False, "error": "Не указан путь сохранения"}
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
            if dest_ext and dest_ext != src_ext and dest_ext in ext_to_fmt:
                with Image.open(src) as im:
                    im.load()
                    _save_pil_image(im, dest, ext_to_fmt[dest_ext], quality=int(info.get("quality") or 92))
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
        target_dir = Path(str(dest_dir or "").strip())
        if not str(target_dir):
            return {"ok": False, "error": "Не выбрана папка сохранения"}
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

    def unload_model(self) -> bool:
        with self._infer_lock:
            with self._lock:
                sess = self._session
                self._session = None
                self._session_key = None
            unloaded_face = self._face_restorer.unload()
        if sess is not None:
            del sess
            gc.collect()
            return True
        return unloaded_face

    def unload_if_idle(self) -> bool:
        if self._batch_running:
            return False
        if not self._infer_lock.acquire(blocking=False):
            return False
        try:
            with self._lock:
                sess = self._session
                self._session = None
                self._session_key = None
            unloaded_face = self._face_restorer.unload()
        finally:
            self._infer_lock.release()
        if sess is not None:
            del sess
            gc.collect()
            return True
        return unloaded_face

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
        return {
            "gpu_available": bool(gpu_provider),
            "gpu_provider": gpu_provider,
            "gpu_label": gpu_label,
            "providers": providers,
        }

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
        p = UPSCALE_MODELS_DIR / meta["filename"]
        try:
            if p.is_file():
                sz = p.stat().st_size
                return sz >= int(meta["min_bytes"]), sz
        except OSError:
            pass
        return False, 0

    def get_models_status(self) -> dict[str, Any]:
        ensure_directories()
        with self._lock:
            active_dls = set(self._downloads.keys())
        items: list[dict[str, Any]] = []
        for meta in UPSCALE_MODELS:
            installed, actual_size = self._file_installed(meta)
            items.append(
                {
                    "id": meta["id"],
                    "name": meta["name"],
                    "scale": meta["scale"],
                    "tag": meta["tag"],
                    "desc": meta["desc"],
                    "best_for": meta.get("best_for", ""),
                    "avoid_for": meta.get("avoid_for", ""),
                    "size_mb": meta["size_mb"],
                    "installed": installed,
                    "downloading": meta["id"] in active_dls,
                    "size_label": format_file_size(actual_size) if installed else f"~{meta['size_mb']} МБ",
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
                    "size_label": format_file_size(m_size + (det_size if det_ok else 0)) if installed else f"~{est_mb} МБ",
                }
            )
        return {
            "models": items,
            "face_models": face_items,
            "hardware": self.get_hardware_info(),
        }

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
                if is_face and not det_ok:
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
        if self._batch_running:
            return {"ok": False, "error": "Нельзя удалять модель во время апскейла"}
        mid = meta["id"]
        if is_face:
            self._face_restorer.unload_model(mid)
        else:
            with self._lock:
                if self._session_key and self._session_key[0] == mid:
                    self.unload_model()
        p = self._model_path(mid)
        try:
            if p.exists():
                p.unlink(missing_ok=True)
            # Clean up shared face detector if no face restoration models remain
            if is_face and not any(self._file_installed(fm)[0] for fm in FACE_RESTORE_MODELS):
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
        with self._lock:
            if self._session is not None and self._session_key == key:
                return self._session, resolved_dev
            if self._session is not None:
                old = self._session
                self._session = None
                self._session_key = None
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
            self._session_key = (model_id, resolved_dev)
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
            if fixed_h is not None and th < fixed_h:
                pad_h = fixed_h - th
            if fixed_w is not None and tw < fixed_w:
                pad_w = fixed_w - tw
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
    # Inspection (Files & Folders)
    # ------------------------------------------------------------------
    def inspect_images(self, paths: list[str]) -> dict[str, Any]:
        items: list[dict[str, Any]] = []
        viewer = getattr(self._api, "_viewer", None)
        for raw in paths or []:
            raw_str = str(raw or "").strip()
            if not raw_str:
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
        d = Path(str(folder_path or "").strip())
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
        with self._lock:
            if self._batch_running:
                return {"ok": False, "error": "Апскейл уже выполняется"}

        clean_files = [str(f).strip() for f in (files or []) if str(f).strip() and Path(str(f).strip()).is_file()]
        if not clean_files:
            return {"ok": False, "error": "Добавь хотя бы одно изображение в очередь"}

        opts = dict(options or {})
        model_id = str(opts.get("model_id") or "realesrgan_x4plus").strip()
        meta = _MODELS_BY_ID.get(model_id)
        if not meta:
            return {"ok": False, "error": "Выбери модель апскейла"}
        m_path = self._model_path(model_id)
        if not m_path.is_file() or m_path.stat().st_size < int(meta["min_bytes"]):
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
        face_strength = max(0.1, min(1.0, float(opts.get("face_strength", 0.85))))
        face_fidelity = max(0.0, min(1.0, float(opts.get("face_fidelity", 0.55))))

        device = str(opts.get("device") or "auto").strip().lower()
        render_busy = bool(self._api.get_render_status().get("running"))
        if render_busy and device in ("auto", "gpu"):
            return {
                "ok": False,
                "render_busy": True,
                "error": "Сейчас идёт рендер Blender. Запусти апскейл на CPU или дождись окончания рендера.",
            }

        self._cancel_idle_timer()
        with self._lock:
            self._batch_running = True
            self._batch_cancel.clear()

        scale_mode = str(opts.get("scale_mode") or f"{meta['scale']}x").strip().lower()
        exact_side = max(64, min(16384, int(opts.get("exact_side") or 2048)))
        seamless = bool(opts.get("seamless", False))
        preserve_alpha = bool(opts.get("preserve_alpha", True))
        out_format = str(opts.get("format") or "source").strip().upper()
        quality = max(10, min(100, int(opts.get("quality") or 92)))
        suffix = sanitize_filename(str(opts.get("suffix") or f"_{meta['scale']}x")).strip() or f"_{meta['scale']}x"
        out_mode = str(opts.get("output_mode") or "same_dir").strip().lower()
        is_manual_save = out_mode == "manual"
        custom_dir = str(opts.get("output_dir") or "").strip()
        raw_tile = opts.get("tile_size")
        overlap = max(8, min(64, int(opts.get("overlap") or 24)))

        def _worker() -> None:
            t_start = time.monotonic()
            results: list[dict[str, Any]] = []
            completed = 0
            failed = 0
            last_out_dir = "" if is_manual_save else (custom_dir if (out_mode == "custom_dir" and custom_dir) else "")
            viewer = getattr(self._api, "_viewer", None)
            try:
                with self._infer_lock:
                    sess, active_provider = self._ensure_session(model_id, device)
                    model_scale = int(meta["scale"])
                    run_tile = self._make_session_runner(sess, model_scale)
                    is_gpu = active_provider != "CPUExecutionProvider"
                    face_providers = [active_provider, "CPUExecutionProvider"] if is_gpu else ["CPUExecutionProvider"]
                    face_dev = active_provider if is_gpu else "cpu"
                    if raw_tile in (None, "", "auto", 0, "0"):
                        tile_size = 512 if is_gpu else 256
                    else:
                        tile_size = max(128, min(1024, int(raw_tile)))
                    inp_shape = list(sess.get_inputs()[0].shape or [])
                    fixed_dims = [
                        d for d in inp_shape[2:4] if isinstance(d, int) and d > 0
                    ] if len(inp_shape) == 4 else []
                    eff_overlap = overlap
                    if fixed_dims:
                        tile_size = min(tile_size, min(fixed_dims))
                        eff_overlap = min(eff_overlap, max(8, tile_size // 4))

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
                            pil_img, _pmeta = load_image_pil(src_path, tone_map="reinhard")
                            src_w, src_h = pil_img.size
                            src_rgb_pil = pil_img if pil_img.mode == "RGB" else pil_img.convert("RGB")
                            has_alpha = pil_img.mode in ("RGBA", "LA", "PA")
                            if has_alpha:
                                rgba = pil_img.convert("RGBA")
                                rgba_arr = np.asarray(rgba, dtype=np.float32) / 255.0
                                rgb_f = rgba_arr[:, :, :3]
                                alpha_u8 = np.asarray(rgba.split()[-1], dtype=np.uint8)
                                if preserve_alpha:
                                    rgb_f = clean_transparent_rgb_edges(rgb_f, alpha_u8, iterations=4)
                            else:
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

                            up_rgb = upscale_rgb_tiled(
                                rgb_f,
                                run_tile,
                                scale=model_scale,
                                tile_size=tile_size,
                                overlap=eff_overlap,
                                seamless=seamless,
                                cancel_event=self._batch_cancel,
                                on_tile_progress=_on_tile,
                            )
                            up_u8 = np.clip(np.rint(up_rgb * 255.0), 0, 255).astype(np.uint8)
                            out_img = Image.fromarray(up_u8, mode="RGB")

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
                                while out_path.exists() and out_path.resolve() == src_path.resolve():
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
                self._api._emit(
                    "upscaler_done",
                    {
                        "ok": not cancelled and failed == 0,
                        "cancelled": cancelled,
                        "completed": completed,
                        "failed": failed,
                        "manual_save": is_manual_save,
                        "output_dir": "" if is_manual_save else last_out_dir,
                        "elapsed": round(time.monotonic() - t_start, 2),
                        "results": results,
                    },
                    target="main",
                )
            except Exception as exc:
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
                with self._lock:
                    self._batch_running = False
                self._schedule_idle_unload()

        threading.Thread(target=_worker, daemon=True, name="MultiTool-UpscaleWorker").start()
        return {"ok": True}

    def cancel_batch(self) -> dict[str, Any]:
        self._batch_cancel.set()
        return {"ok": True}
