"""Converter & Batch Processing service: images, EXR/HDR tone mapping, palette, ONNX BG removal, PyAV video/sequences, and batch audio."""
from __future__ import annotations

import hashlib
import os
import re
import threading
import time
import urllib.request
import uuid
from fractions import Fraction
from pathlib import Path
from typing import Any, Callable

import av
import numpy as np
from PIL import Image

from ..config import MODELS_DIR, ensure_directories, sanitize_filename
from ..media_utils import (
    AUDIO_EXTENSIONS,
    IMAGE_EXTENSIONS,
    VIDEO_EXTENSIONS,
    detect_sequence_in_folder,
    format_file_size,
    load_image_pil,
    probe_image_metadata,
)
from ..system_utils import is_unc_path

BG_MODEL_NAME = "u2netp"
BG_MODEL_FILENAME = "u2netp.onnx"
BG_MODEL_PATH = MODELS_DIR / BG_MODEL_FILENAME
BG_MODEL_URL = "https://github.com/danielgatis/rembg/releases/download/v0.0.0/u2netp.onnx"
BG_MODEL_SHA256 = "309c8469258dda742793dce0ebea8e6dd393174f89934733ecc8b14c76f4ddd8"
BG_MODEL_MIN_BYTES = 2_000_000  # ~4.7 MB actual size

_BG_MODEL_DOWNLOAD_LOCK = threading.Lock()
_ALPHA_IMAGE_FORMATS = {"PNG", "WEBP", "AVIF", "TIFF", "TIF", "ICO", "TGA", "DDS", "QOI", "GIF"}
_AUDIO_EXTRACT_PRESETS = {
    "audio_mp3": "MP3",
    "audio_wav": "WAV",
    "audio_flac": "FLAC",
    "audio_m4a": "M4A",
    "audio_aac": "AAC",
    "audio_ogg": "OGG",
    "audio_opus": "OPUS",
}


def _make_even(value: int) -> int:
    val = max(2, int(value))
    return val if (val % 2 == 0) else (val + 1)


def _compute_resized_dimensions(
    w: int,
    h: int,
    resize_mode: str,
    resize_value: int,
) -> tuple[int, int]:
    if resize_mode == "none" or resize_value <= 0:
        return w, h
    if resize_mode == "width":
        nw = max(1, min(16384, int(resize_value)))
        nh = max(1, int(round(h * (nw / float(w)))))
        return nw, nh
    if resize_mode == "height":
        nh = max(1, min(16384, int(resize_value)))
        nw = max(1, int(round(w * (nh / float(h)))))
        return nw, nh
    if resize_mode == "percent":
        pct = max(5, min(400, int(resize_value))) / 100.0
        return max(1, int(round(w * pct))), max(1, int(round(h * pct)))
    if resize_mode == "preset":
        target = max(64, min(8192, int(resize_value)))
        longest = max(w, h)
        if longest == target:
            return w, h
        scale = target / float(longest)
        return max(1, int(round(w * scale))), max(1, int(round(h * scale)))
    return w, h


def extract_color_palette(image_path: str | Path, color_count: int = 6) -> dict[str, Any]:
    """Extract 5-8 dominant colors (HEX + RGB + share %) from an image."""
    p = Path(image_path)
    if not p.is_file():
        return {"ok": False, "error": f"Файл не найден: {image_path}"}
    count = max(5, min(8, int(color_count or 6)))
    try:
        img, _meta = load_image_pil(p, max_side=256, tone_map="reinhard")
    except Exception as exc:
        return {"ok": False, "error": f"Не удалось открыть изображение: {exc}"}

    if img.mode == "RGBA":
        arr = np.asarray(img)
        opaque_mask = arr[:, :, 3] >= 32
        rgb_pixels = arr[:, :, :3][opaque_mask]
        if rgb_pixels.size == 0:
            rgb_pixels = arr[:, :, :3].reshape(-1, 3)
        n_pix = len(rgb_pixels)
        side = max(1, int(np.ceil(np.sqrt(n_pix))))
        padded = np.zeros((side * side, 3), dtype=np.uint8)
        padded[:n_pix] = rgb_pixels
        if n_pix < side * side:
            padded[n_pix:] = rgb_pixels[: side * side - n_pix]
        work_img = Image.fromarray(padded.reshape((side, side, 3)), mode="RGB")
    else:
        work_img = img.convert("RGB")

    quant_n = min(32, count * 3)
    quantized = work_img.quantize(colors=quant_n, method=Image.Quantize.MEDIANCUT)
    raw_palette = quantized.getpalette() or []
    hist = quantized.histogram()[:quant_n]
    total_px = max(1, sum(hist))

    clusters: list[tuple[int, tuple[int, int, int]]] = []
    for idx, freq in enumerate(hist):
        if freq <= 0:
            continue
        base = idx * 3
        if base + 2 < len(raw_palette):
            rgb = (int(raw_palette[base]), int(raw_palette[base + 1]), int(raw_palette[base + 2]))
            clusters.append((int(freq), rgb))
    clusters.sort(key=lambda item: item[0], reverse=True)

    selected: list[tuple[int, tuple[int, int, int]]] = []
    for min_dist in (36.0, 18.0, 0.0):
        for freq, rgb in clusters:
            if len(selected) >= count:
                break
            if any(
                ((rgb[0] - s[1][0]) ** 2 + (rgb[1] - s[1][1]) ** 2 + (rgb[2] - s[1][2]) ** 2) ** 0.5
                < min_dist
                for s in selected
            ):
                continue
            if any(rgb == s[1] for s in selected):
                continue
            selected.append((freq, rgb))
        if len(selected) >= count:
            break

    colors: list[dict[str, Any]] = []
    for freq, (r, g, b) in selected[:count]:
        hex_code = f"#{r:02X}{g:02X}{b:02X}"
        colors.append(
            {
                "hex": hex_code,
                "rgb": [r, g, b],
                "rgb_str": f"rgb({r}, {g}, {b})",
                "percent": round((freq / total_px) * 100.0, 1),
            }
        )

    return {
        "ok": True,
        "path": str(p),
        "name": p.name,
        "colors": colors,
    }


def _flatten_rgb(img: Image.Image, bg_color: tuple[int, int, int] = (0, 0, 0)) -> Image.Image:
    if img.mode in ("RGBA", "LA", "PA"):
        bg = Image.new("RGB", img.size, bg_color)
        bg.paste(img, mask=img.split()[-1])
        return bg
    return img.convert("RGB")


def _save_pil_image(
    img: Image.Image,
    out_path: Path,
    fmt: str,
    quality: int = 90,
) -> None:
    fmt_up = fmt.upper()
    q = max(10, min(100, int(quality)))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if fmt_up in ("JPG", "JPEG"):
        _flatten_rgb(img).save(out_path, format="JPEG", quality=q, optimize=True)
    elif fmt_up == "WEBP":
        save_img = img if img.mode in ("RGB", "RGBA") else img.convert("RGBA")
        save_img.save(out_path, format="WEBP", quality=q, method=4)
    elif fmt_up == "AVIF":
        save_img = img if img.mode in ("RGB", "RGBA") else img.convert("RGBA")
        save_img.save(out_path, format="AVIF", quality=q)
    elif fmt_up in ("TIF", "TIFF"):
        save_img = img if img.mode in ("RGB", "RGBA") else img.convert("RGB")
        save_img.save(out_path, format="TIFF", compression="tiff_deflate")
    elif fmt_up == "BMP":
        _flatten_rgb(img).save(out_path, format="BMP")
    elif fmt_up == "ICO":
        rgba = img.convert("RGBA")
        side = max(rgba.width, rgba.height)
        if rgba.width != rgba.height:
            sq = Image.new("RGBA", (side, side), (0, 0, 0, 0))
            sq.paste(rgba, ((side - rgba.width) // 2, (side - rgba.height) // 2))
            rgba = sq
        if side > 256:
            rgba = rgba.resize((256, 256), Image.Resampling.LANCZOS)
            side = 256
        sizes = [(s, s) for s in (16, 32, 48, 64, 128, 256) if s <= side]
        if not sizes:
            sizes = [(max(16, side), max(16, side))]
        rgba.save(out_path, format="ICO", sizes=sizes)
    elif fmt_up == "TGA":
        save_img = img if img.mode in ("RGB", "RGBA") else img.convert("RGBA")
        save_img.save(out_path, format="TGA")
    elif fmt_up == "DDS":
        save_img = img if img.mode in ("RGB", "RGBA") else img.convert("RGBA")
        save_img.save(out_path, format="DDS")
    elif fmt_up == "QOI":
        save_img = img if img.mode in ("RGB", "RGBA") else img.convert("RGBA")
        save_img.save(out_path, format="QOI")
    elif fmt_up == "GIF":
        save_img = img if img.mode in ("RGB", "RGBA") else img.convert("RGBA")
        save_img.save(out_path, format="GIF")
    elif fmt_up == "PDF":
        _flatten_rgb(img, bg_color=(255, 255, 255)).save(out_path, format="PDF", resolution=150.0)
    else:
        save_img = img if img.mode in ("RGB", "RGBA") else img.convert("RGBA")
        save_img.save(out_path, format="PNG", compress_level=6)


def _format_ext(fmt: str) -> str:
    return {
        "PNG": ".png",
        "JPEG": ".jpg",
        "JPG": ".jpg",
        "WEBP": ".webp",
        "AVIF": ".avif",
        "TIFF": ".tiff",
        "TIF": ".tiff",
        "BMP": ".bmp",
        "ICO": ".ico",
        "TGA": ".tga",
        "DDS": ".dds",
        "QOI": ".qoi",
        "GIF": ".gif",
        "PDF": ".pdf",
    }.get(fmt.upper(), ".png")


def _audio_format_ext(fmt: str) -> str:
    return {
        "MP3": ".mp3",
        "WAV": ".wav",
        "FLAC": ".flac",
        "M4A": ".m4a",
        "AAC": ".aac",
        "OGG": ".ogg",
        "OPUS": ".opus",
    }.get(fmt.upper(), ".mp3")


def _unique_output_path(path: Path) -> Path:
    if not path.exists():
        return path
    stem = path.stem
    suffix = path.suffix
    parent = path.parent
    for idx in range(1, 1000):
        cand = parent / f"{stem}_{idx}{suffix}"
        if not cand.exists():
            return cand
    return parent / f"{stem}_{uuid.uuid4().hex[:6]}{suffix}"


class _FrameSourceIterator:
    """Closeable frame iterator that always owns and closes its PyAV container cleanly."""

    def __init__(self, source_path: Path, source_type: str, tone_map: str) -> None:
        self.source_type = source_type
        self.tone_map = tone_map
        self.total_frames = 0
        self.source_fps = 0.0
        self._closed = False
        self._container: Any = None
        self._v_stream: Any = None
        self._alpha_dec: Any = None
        self._ordered_paths: list[Path] = []
        self._iter: Any = None

        if source_type == "sequence":
            seq = detect_sequence_in_folder(source_path)
            fmap = seq.get("frames_map") or {}
            self._ordered_paths = [
                Path(fmap[k]["path"])
                for k in sorted(fmap.keys())
                if fmap[k]["size_bytes"] > 0
            ]
            self.total_frames = len(self._ordered_paths)
            self._iter = self._gen_seq()
            return

        container = av.open(str(source_path))
        try:
            v_stream = next((s for s in container.streams if s.type == "video"), None)
            if v_stream is None:
                container.close()
                raise ValueError("Видеопоток не найден")
            self._container = container
            self._v_stream = v_stream
            self.source_fps = float(v_stream.average_rate) if v_stream.average_rate else 24.0
            total = int(v_stream.frames or 0)
            if total <= 0 and container.duration:
                total = max(1, int(round((float(container.duration) / av.time_base) * self.source_fps)))
            elif total <= 0 and v_stream.duration and v_stream.time_base:
                total = max(1, int(round(float(v_stream.duration * v_stream.time_base) * self.source_fps)))
            self.total_frames = total

            # FFmpeg's native vp9 decoder drops WebM BlockAdditional alpha unless libvpx-vp9 is used
            if (
                str(v_stream.codec_context.name or "") == "vp9"
                and str(v_stream.metadata.get("alpha_mode") or "") == "1"
                and "libvpx-vp9" in av.codecs_available
            ):
                try:
                    self._alpha_dec = av.CodecContext.create("libvpx-vp9", "r")
                except Exception:
                    self._alpha_dec = None

            self._iter = self._gen_vid()
        except Exception:
            self.close()
            raise

    @staticmethod
    def _av_frame_to_pil(frame: Any) -> Image.Image:
        fmt_name = str(frame.format.name or "")
        if "a" in fmt_name and not fmt_name.startswith("gray"):
            return Image.fromarray(frame.to_ndarray(format="rgba"), mode="RGBA")
        return frame.to_image()

    def _gen_seq(self):
        for fp in self._ordered_paths:
            img, _ = load_image_pil(fp, tone_map=self.tone_map)
            yield img

    def _gen_vid(self):
        try:
            if self._alpha_dec is not None:
                for pkt in self._container.demux(self._v_stream):
                    for frame in self._alpha_dec.decode(pkt):
                        yield self._av_frame_to_pil(frame)
                for frame in self._alpha_dec.decode(None):
                    yield self._av_frame_to_pil(frame)
            else:
                for frame in self._container.decode(self._v_stream):
                    yield self._av_frame_to_pil(frame)
        finally:
            self.close()

    def __iter__(self):
        return self

    def __next__(self) -> Image.Image:
        if self._closed or self._iter is None:
            raise StopIteration
        return next(self._iter)

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._iter is not None:
            try:
                self._iter.close()
            except Exception:
                pass
            self._iter = None
        if self._container is not None:
            try:
                self._container.close()
            except Exception:
                pass
            self._container = None


class ConverterService:
    """Handles batch image conversion, ONNX background removal, color palettes, PyAV video/sequences, and batch audio."""

    def __init__(self, host_api: Any) -> None:
        self._api = host_api
        self._lock = threading.RLock()
        self._ort_session: Any = None
        self._ort_input_name: str = ""

        # Image batch job state
        self._batch_running = False
        self._batch_cancel = threading.Event()
        self._batch_thread: threading.Thread | None = None

        # Video/sequence job state
        self._video_running = False
        self._video_cancel = threading.Event()
        self._video_thread: threading.Thread | None = None

        # Audio batch job state
        self._audio_running = False
        self._audio_cancel = threading.Event()
        self._audio_thread: threading.Thread | None = None

        # ONNX model download state (counter handles concurrent download_bg_model + batch auto-download)
        self._model_dl_active_count = 0
        self._model_cancel = threading.Event()
        self._active_model_cancels: list[threading.Event] = []
        self._model_thread: threading.Thread | None = None

    def _viewer(self) -> Any:
        return getattr(self._api, "_viewer", None)

    def shutdown(self) -> None:
        self._batch_cancel.set()
        self._video_cancel.set()
        self._audio_cancel.set()
        self._model_cancel.set()
        with self._lock:
            for ev in list(self._active_model_cancels):
                ev.set()

    def is_busy(self) -> bool:
        with self._lock:
            return bool(
                self._batch_running
                or self._video_running
                or self._audio_running
                or self._model_dl_active_count > 0
            )

    # ------------------------------------------------------------------
    # ONNX Background Removal Model (On-Demand Download + Inference)
    # ------------------------------------------------------------------
    def get_bg_model_status(self) -> dict[str, Any]:
        installed = False
        size_bytes = 0
        try:
            if BG_MODEL_PATH.is_file():
                size_bytes = int(BG_MODEL_PATH.stat().st_size)
                installed = size_bytes >= BG_MODEL_MIN_BYTES
        except OSError:
            pass
        with self._lock:
            downloading = self._model_dl_active_count > 0
        return {
            "model_name": BG_MODEL_NAME,
            "filename": BG_MODEL_FILENAME,
            "path": str(BG_MODEL_PATH),
            "installed": installed,
            "downloading": downloading,
            "size_bytes": size_bytes,
            "size_label": format_file_size(size_bytes) if size_bytes > 0 else "~4.7 МБ",
        }

    def _download_bg_model_sync(
        self,
        stop_event: threading.Event,
        on_progress: Callable[[int, str], None] | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            self._active_model_cancels.append(stop_event)
        try:
            with _BG_MODEL_DOWNLOAD_LOCK:
                if stop_event.is_set():
                    return {"ok": False, "cancelled": True, "error": "Загрузка модели отменена"}
                ensure_directories()
                if BG_MODEL_PATH.is_file() and BG_MODEL_PATH.stat().st_size >= BG_MODEL_MIN_BYTES:
                    return {"ok": True, "path": str(BG_MODEL_PATH)}

                tmp_path = MODELS_DIR / f"{BG_MODEL_FILENAME}.{uuid.uuid4().hex[:8]}.tmp"
                if on_progress:
                    on_progress(0, "Скачиваю модель удаления фона (u2netp, ~4.7 МБ)...")
                try:
                    req = urllib.request.Request(
                        BG_MODEL_URL,
                        headers={"User-Agent": "MultiTool/1.0"},
                    )
                    hasher = hashlib.sha256()
                    with urllib.request.urlopen(req, timeout=40) as resp:
                        total = int(resp.headers.get("Content-Length") or 0)
                        downloaded = 0
                        last_report = 0.0
                        with tmp_path.open("wb") as fh:
                            while True:
                                if stop_event.is_set():
                                    return {"ok": False, "cancelled": True, "error": "Загрузка модели отменена"}
                                chunk = resp.read(128 * 1024)
                                if not chunk:
                                    break
                                fh.write(chunk)
                                hasher.update(chunk)
                                downloaded += len(chunk)
                                now = time.monotonic()
                                if on_progress and total > 0 and (now - last_report) >= 0.25:
                                    pct = int(min(99, round((downloaded / total) * 100)))
                                    on_progress(pct, f"Скачиваю модель u2netp ({pct}%)...")
                                    last_report = now

                    if stop_event.is_set():
                        return {"ok": False, "cancelled": True, "error": "Загрузка модели отменена"}
                    if tmp_path.stat().st_size < BG_MODEL_MIN_BYTES:
                        return {"ok": False, "error": "Скачанный файл модели u2netp повреждён"}
                    actual_sha256 = hasher.hexdigest().lower()
                    if actual_sha256 != BG_MODEL_SHA256:
                        return {
                            "ok": False,
                            "error": "Контрольная сумма SHA-256 модели u2netp не совпала",
                        }
                    os.replace(tmp_path, BG_MODEL_PATH)
                    if on_progress:
                        on_progress(100, "Модель удаления фона готова")
                    return {"ok": True, "path": str(BG_MODEL_PATH)}
                except Exception as exc:
                    return {"ok": False, "error": f"Не удалось скачать модель u2netp: {exc}"}
                finally:
                    try:
                        if tmp_path.exists():
                            tmp_path.unlink(missing_ok=True)
                    except Exception:
                        pass
        finally:
            with self._lock:
                try:
                    self._active_model_cancels.remove(stop_event)
                except ValueError:
                    pass

    def download_bg_model(self) -> dict[str, Any]:
        st = self.get_bg_model_status()
        if st["installed"]:
            return {"ok": True, "already_installed": True, "status": st}
        with self._lock:
            if self._model_dl_active_count > 0:
                return {"ok": True, "downloading": True}
            self._model_dl_active_count += 1
            self._model_cancel = threading.Event()
            ev = self._model_cancel

        def _worker() -> None:
            res: dict[str, Any] = {"ok": False, "error": "Ошибка загрузки модели"}
            try:
                res = self._download_bg_model_sync(
                    ev,
                    on_progress=lambda pct, msg: self._api._emit(
                        "converter_model_progress",
                        {"status": "downloading", "percent": pct, "message": msg},
                    ),
                )
            except Exception as exc:
                res = {"ok": False, "error": str(exc)}
            finally:
                with self._lock:
                    self._model_dl_active_count = max(0, self._model_dl_active_count - 1)

            # Emit final status AFTER _model_downloading is reset so UI receives downloading=False
            final_status = self.get_bg_model_status()
            if res.get("ok"):
                self._api._emit(
                    "converter_model_progress",
                    {
                        "status": "ready",
                        "percent": 100,
                        "message": "Модель u2netp готова к работе",
                        "model_status": final_status,
                    },
                )
            elif res.get("cancelled"):
                self._api._emit(
                    "converter_model_progress",
                    {
                        "status": "cancelled",
                        "percent": 0,
                        "message": "Загрузка отменена",
                        "model_status": final_status,
                    },
                )
            else:
                self._api._emit(
                    "converter_model_progress",
                    {
                        "status": "error",
                        "percent": 0,
                        "error": str(res.get("error") or "Ошибка загрузки модели"),
                        "model_status": final_status,
                    },
                )

        self._model_thread = threading.Thread(
            target=_worker, daemon=True, name="MultiTool-BgModelDownload"
        )
        self._model_thread.start()
        return {"ok": True, "downloading": True}

    def cancel_bg_model_download(self) -> dict[str, Any]:
        self._model_cancel.set()
        with self._lock:
            for ev in list(self._active_model_cancels):
                ev.set()
        return {"ok": True}

    def _get_ort_session(self) -> tuple[Any, str]:
        with self._lock:
            if self._ort_session is not None:
                return self._ort_session, self._ort_input_name
        import onnxruntime as ort

        opts = ort.SessionOptions()
        opts.intra_op_num_threads = max(1, min(8, os.cpu_count() or 4))
        session = ort.InferenceSession(
            str(BG_MODEL_PATH),
            sess_options=opts,
            providers=["CPUExecutionProvider"],
        )
        input_name = session.get_inputs()[0].name
        with self._lock:
            self._ort_session = session
            self._ort_input_name = input_name
        return session, input_name

    def remove_background_pil(self, img: Image.Image) -> Image.Image:
        """Run u2netp ONNX inference to remove background and return RGBA image."""
        session, input_name = self._get_ort_session()
        orig_w, orig_h = img.size
        rgb = img.convert("RGB")

        resized = rgb.resize((320, 320), Image.Resampling.BILINEAR)
        arr = np.asarray(resized, dtype=np.float32) / 255.0
        mean = np.array([0.485, 0.456, 0.406], dtype=np.float32)
        std = np.array([0.229, 0.224, 0.225], dtype=np.float32)
        norm = (arr - mean) / std
        inp = np.transpose(norm, (2, 0, 1))[None, :, :, :].astype(np.float32)

        outputs = session.run(None, {input_name: inp})
        pred = np.asarray(outputs[0][0, 0], dtype=np.float32)
        p_min = float(pred.min())
        p_max = float(pred.max())
        if p_max - p_min > 1e-6:
            pred = (pred - p_min) / (p_max - p_min)
        else:
            pred = np.zeros_like(pred)

        mask_u8 = np.clip(np.rint(pred * 255.0), 0, 255).astype(np.uint8)
        mask_img = Image.fromarray(mask_u8, mode="L").resize((orig_w, orig_h), Image.Resampling.LANCZOS)

        out = rgb.convert("RGBA")
        out.putalpha(mask_img)
        return out

    # ------------------------------------------------------------------
    # Image Inspection & Palette
    # ------------------------------------------------------------------
    def inspect_images(self, paths: list[str]) -> dict[str, Any]:
        items: list[dict[str, Any]] = []
        skipped: list[str] = []
        viewer = self._viewer()
        for raw in paths or []:
            raw_s = str(raw or "").strip()
            if not raw_s or is_unc_path(raw_s):
                skipped.append(raw_s or "(пустой путь)")
                continue
            p = Path(raw_s)
            if not p.is_file() or p.suffix.lower() not in IMAGE_EXTENSIONS:
                skipped.append(raw_s)
                continue
            try:
                meta = probe_image_metadata(p)
                if viewer is not None:
                    meta["preview_url"] = viewer.build_image_url(p, max_side=960)
                    meta["thumb_url"] = viewer.build_image_url(p, max_side=240)
                items.append(meta)
            except Exception:
                skipped.append(p.name)
        return {"ok": True, "items": items, "skipped": skipped}

    def extract_palette(self, image_path: str, color_count: int = 6) -> dict[str, Any]:
        res = extract_color_palette(image_path, color_count=color_count)
        if res.get("ok"):
            stats_svc = getattr(self._api, "_stats", None)
            if stats_svc is not None:
                try:
                    stats_svc.record_converter_palette()
                except Exception:
                    pass
        return res

    # ------------------------------------------------------------------
    # Batch Image Conversion
    # ------------------------------------------------------------------
    def start_image_batch(
        self,
        files: list[str],
        options: dict[str, Any],
    ) -> dict[str, Any]:
        clean_files = [str(f).strip() for f in (files or []) if str(f).strip()]
        if not clean_files:
            return {"ok": False, "error": "Добавь хотя бы одно изображение в очередь"}

        opts = dict(options or {})
        output_mode_pre = str(opts.get("output_mode") or "same_dir")
        custom_dir_pre = str(opts.get("output_dir") or "").strip()
        if output_mode_pre == "custom_dir" and not custom_dir_pre:
            return {"ok": False, "error": "Выбери папку вывода"}

        with self._lock:
            if self._batch_running:
                return {"ok": False, "error": "Пакетная конвертация уже выполняется"}
            self._batch_running = True
            self._batch_cancel = threading.Event()
            cancel_ev = self._batch_cancel

        def _worker() -> None:
            completed = 0
            failed = 0
            cancelled = False
            results: list[dict[str, Any]] = []
            last_out_dir = ""
            total = len(clean_files)
            fatal_error = ""
            viewer = self._viewer()

            try:
                remove_bg = bool(opts.get("remove_bg", False))
                req_fmt = str(opts.get("output_format") or "PNG").upper()
                if remove_bg and req_fmt not in _ALPHA_IMAGE_FORMATS:
                    req_fmt = "PNG"

                quality = max(10, min(100, int(opts.get("quality", 90) or 90)))
                resize_mode = str(opts.get("resize_mode") or "none")
                try:
                    resize_value = int(opts.get("resize_value", 0) or 0)
                except (TypeError, ValueError):
                    resize_value = 0
                tone_map = str(opts.get("tone_map") or "reinhard")
                if tone_map not in ("reinhard", "clamp"):
                    tone_map = "reinhard"

                output_mode = str(opts.get("output_mode") or "same_dir")
                raw_suffix = opts.get("suffix")
                if raw_suffix is None:
                    suffix = "_nobg" if remove_bg else ("_conv" if output_mode != "custom_dir" else "")
                else:
                    suffix = str(raw_suffix)
                custom_dir_raw = str(opts.get("output_dir") or "").strip()

                if remove_bg and not self.get_bg_model_status()["installed"]:
                    with self._lock:
                        self._model_dl_active_count += 1
                    self._api._emit(
                        "converter_model_progress",
                        {
                            "status": "downloading",
                            "percent": 0,
                            "message": "Скачиваю модель удаления фона u2netp (~4.7 МБ)...",
                        },
                    )
                    self._api._emit(
                        "converter_batch_progress",
                        {
                            "done": 0,
                            "total": total,
                            "percent": 0,
                            "message": "Скачиваю модель удаления фона u2netp (~4.7 МБ)...",
                        },
                    )

                    def _on_batch_model_progress(pct: int, msg: str) -> None:
                        self._api._emit(
                            "converter_model_progress",
                            {"status": "downloading", "percent": pct, "message": msg},
                        )
                        self._api._emit(
                            "converter_batch_progress",
                            {"done": 0, "total": total, "percent": 0, "message": msg},
                        )

                    try:
                        dl = self._download_bg_model_sync(
                            cancel_ev,
                            on_progress=_on_batch_model_progress,
                        )
                    finally:
                        with self._lock:
                            self._model_dl_active_count = max(0, self._model_dl_active_count - 1)

                    self._api._emit(
                        "converter_model_progress",
                        {
                            "status": "ready" if dl.get("ok") else ("cancelled" if dl.get("cancelled") else "error"),
                            "percent": 100 if dl.get("ok") else 0,
                            "message": "Модель u2netp готова" if dl.get("ok") else str(dl.get("error") or ""),
                            "model_status": self.get_bg_model_status(),
                        },
                    )
                    if not dl.get("ok"):
                        cancelled = bool(dl.get("cancelled"))
                        fatal_error = str(dl.get("error") or "Не удалось загрузить модель")
                        failed = 0 if cancelled else total
                        return

                ext = _format_ext(req_fmt)

                for idx, raw_path in enumerate(clean_files):
                    if cancel_ev.is_set():
                        cancelled = True
                        break

                    src = Path(raw_path)
                    self._api._emit(
                        "converter_batch_progress",
                        {
                            "done": idx,
                            "total": total,
                            "file_index": idx,
                            "file_path": raw_path,
                            "file_status": "processing",
                            "percent": int(round((idx / total) * 100)),
                            "message": f"Обработка ({idx + 1}/{total}): {src.name}",
                        },
                    )

                    try:
                        if not src.is_file():
                            raise FileNotFoundError(f"Файл не найден: {src.name}")

                        img, _meta = load_image_pil(src, tone_map=tone_map)
                        if cancel_ev.is_set():
                            cancelled = True
                            break

                        w, h = img.size
                        nw, nh = _compute_resized_dimensions(w, h, resize_mode, resize_value)
                        if (nw, nh) != (w, h):
                            img = img.resize((nw, nh), Image.Resampling.LANCZOS)

                        if remove_bg:
                            img = self.remove_background_pil(img)
                            if cancel_ev.is_set():
                                cancelled = True
                                break

                        if output_mode == "custom_dir" and custom_dir_raw:
                            out_dir = Path(custom_dir_raw)
                        else:
                            out_dir = src.parent
                        out_dir.mkdir(parents=True, exist_ok=True)
                        last_out_dir = str(out_dir)

                        clean_suffix = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", suffix).strip().strip(".")
                        if suffix.startswith("_") and clean_suffix and not clean_suffix.startswith("_"):
                            clean_suffix = f"_{clean_suffix}"
                        out_name = f"{src.stem}{clean_suffix}{ext}"
                        candidate_out = out_dir / out_name
                        if candidate_out.resolve() == src.resolve():
                            candidate_out = out_dir / f"{src.stem}_out{ext}"
                        out_path = _unique_output_path(candidate_out)

                        _save_pil_image(img, out_path, req_fmt, quality=quality)
                        out_size = out_path.stat().st_size
                        out_preview_url = (
                            viewer.build_image_url(out_path, max_side=960)
                            if (viewer is not None and out_path.suffix.lower() in IMAGE_EXTENSIONS)
                            else ""
                        )

                        completed += 1
                        item_res = {
                            "src": raw_path,
                            "out": str(out_path),
                            "status": "done",
                            "width": img.width,
                            "height": img.height,
                            "size_bytes": out_size,
                            "size_label": format_file_size(out_size),
                            "preview_url": out_preview_url,
                        }
                        results.append(item_res)
                        self._api._emit(
                            "converter_batch_progress",
                            {
                                "done": idx + 1,
                                "total": total,
                                "file_index": idx,
                                "file_path": raw_path,
                                "file_status": "done",
                                "output_path": str(out_path),
                                "size_bytes": out_size,
                                "size_label": item_res["size_label"],
                                "out_preview_url": out_preview_url,
                                "percent": int(round(((idx + 1) / total) * 100)),
                                "message": f"Готово ({idx + 1}/{total}): {out_path.name}",
                            },
                        )
                    except Exception as exc:
                        failed += 1
                        err_msg = str(exc)
                        results.append({"src": raw_path, "status": "error", "error": err_msg})
                        self._api._emit(
                            "converter_batch_progress",
                            {
                                "done": idx + 1,
                                "total": total,
                                "file_index": idx,
                                "file_path": raw_path,
                                "file_status": "error",
                                "error": err_msg,
                                "percent": int(round(((idx + 1) / total) * 100)),
                                "message": f"Ошибка ({src.name}): {err_msg}",
                            },
                        )
            except Exception as exc:
                fatal_error = str(exc)
                failed = max(1, failed)
            finally:
                with self._lock:
                    self._batch_running = False

            if completed > 0:
                stats_svc = getattr(self._api, "_stats", None)
                if stats_svc is not None:
                    try:
                        total_out_bytes = sum(
                            int(r.get("size_bytes") or 0)
                            for r in results
                            if r.get("status") == "done"
                        )
                        stats_svc.record_converter_images(
                            completed,
                            bg_removed=completed if remove_bg else 0,
                            output_bytes=total_out_bytes,
                        )
                    except Exception:
                        pass

            done_payload: dict[str, Any] = {
                "ok": (not cancelled and failed == 0 and not fatal_error),
                "cancelled": cancelled,
                "completed": completed,
                "failed": failed,
                "output_dir": last_out_dir,
                "results": results,
            }
            if fatal_error:
                done_payload["error"] = fatal_error
            self._api._emit("converter_batch_done", done_payload)

        self._batch_thread = threading.Thread(
            target=_worker, daemon=True, name="MultiTool-ImageBatch"
        )
        self._batch_thread.start()
        return {"ok": True}

    def cancel_image_batch(self) -> dict[str, Any]:
        self._batch_cancel.set()
        return {"ok": True}

    # ------------------------------------------------------------------
    # Audio Inspection & Batch Audio Conversion
    # ------------------------------------------------------------------
    def inspect_audio_files(self, paths: list[str]) -> dict[str, Any]:
        items: list[dict[str, Any]] = []
        skipped: list[str] = []
        viewer = self._viewer()
        allowed = AUDIO_EXTENSIONS | VIDEO_EXTENSIONS
        for raw in paths or []:
            raw_s = str(raw or "").strip()
            if not raw_s or is_unc_path(raw_s):
                skipped.append(raw_s or "(пустой путь)")
                continue
            p = Path(raw_s)
            if not p.is_file() or p.suffix.lower() not in allowed:
                skipped.append(raw_s)
                continue
            try:
                with av.open(str(p)) as container:
                    a_stream = next((s for s in container.streams if s.type == "audio"), None)
                    if a_stream is None:
                        skipped.append(p.name)
                        continue
                    codec_name = str(a_stream.codec_context.name or p.suffix.lstrip(".")).upper()
                    sample_rate = int(a_stream.codec_context.sample_rate or 0)
                    channels = int(a_stream.codec_context.channels or 0)
                    bit_rate = int(a_stream.codec_context.bit_rate or container.bit_rate or 0)
                    duration = 0.0
                    if container.duration:
                        duration = round(float(container.duration) / av.time_base, 2)
                    elif a_stream.duration and a_stream.time_base:
                        duration = round(float(a_stream.duration * a_stream.time_base), 2)
                sz = p.stat().st_size
                items.append(
                    {
                        "path": str(p),
                        "name": p.name,
                        "format": p.suffix.lstrip(".").upper(),
                        "codec": codec_name,
                        "duration": duration,
                        "sample_rate": sample_rate,
                        "channels": channels,
                        "bitrate_kbps": int(round(bit_rate / 1000)) if bit_rate > 0 else 0,
                        "is_video": p.suffix.lower() in VIDEO_EXTENSIONS,
                        "size_bytes": sz,
                        "size_label": format_file_size(sz),
                        "media_url": viewer.build_media_url(p) if viewer is not None else "",
                    }
                )
            except Exception:
                skipped.append(p.name)
        return {"ok": True, "items": items, "skipped": skipped}

    def _transcode_audio_file(
        self,
        *,
        src_path: Path,
        out_path: Path,
        fmt: str,
        bitrate_kbps: int = 192,
        sample_rate: int = 0,
        channels: int = 0,
        wav_bits: int = 16,
        duration: float = 0.0,
        cancel_ev: threading.Event,
        on_progress: Callable[[int], None] | None = None,
    ) -> dict[str, Any]:
        fmt_up = fmt.upper()
        bitrate_bps = max(32, min(512, int(bitrate_kbps or 192))) * 1000

        with av.open(str(src_path)) as in_container:
            a_in = next((s for s in in_container.streams if s.type == "audio"), None)
            if a_in is None:
                return {"ok": False, "error": "Аудиопоток не найден"}

            in_rate = int(a_in.codec_context.sample_rate or 48000)
            in_ch = int(a_in.codec_context.channels or 2)
            if duration <= 0.0:
                if in_container.duration:
                    duration = float(in_container.duration) / av.time_base
                elif a_in.duration and a_in.time_base:
                    duration = float(a_in.duration * a_in.time_base)

            out_ch = channels if channels in (1, 2) else (1 if in_ch == 1 else 2)
            out_layout = "mono" if out_ch == 1 else "stereo"
            out_rate = int(sample_rate) if sample_rate > 0 else in_rate

            mux_format: str | None = None
            codec_opts: dict[str, str] = {}
            set_bitrate = False

            if fmt_up == "WAV":
                is_24 = int(wav_bits or 16) == 24
                codec_name = "pcm_s24le" if is_24 else "pcm_s16le"
                target_fmt = "s32" if is_24 else "s16"
                out_rate = int(sample_rate) if sample_rate > 0 else max(8000, in_rate)
            elif fmt_up == "FLAC":
                codec_name = "flac"
                target_fmt = "s16"
                out_rate = int(sample_rate) if sample_rate > 0 else max(8000, in_rate)
            elif fmt_up == "M4A":
                mux_format = "ipod"
                codec_name = "aac"
                target_fmt = "fltp"
                set_bitrate = True
                if out_rate not in (8000, 11025, 12000, 16000, 22050, 24000, 32000, 44100, 48000):
                    out_rate = 48000
            elif fmt_up == "AAC":
                mux_format = "adts"
                codec_name = "aac"
                target_fmt = "fltp"
                set_bitrate = True
                if out_rate not in (8000, 11025, 12000, 16000, 22050, 24000, 32000, 44100, 48000):
                    out_rate = 48000
            elif fmt_up == "OGG":
                mux_format = "ogg"
                codec_name = "libvorbis" if "libvorbis" in av.codecs_available else "vorbis"
                if codec_name == "vorbis":
                    codec_opts["strict"] = "-2"
                target_fmt = "fltp"
                set_bitrate = True
                if out_rate not in (8000, 16000, 22050, 24000, 32000, 44100, 48000):
                    out_rate = 48000
            elif fmt_up == "OPUS":
                mux_format = "opus"
                codec_name = "libopus"
                target_fmt = "fltp"
                set_bitrate = True
                if out_rate not in (8000, 12000, 16000, 24000, 48000):
                    out_rate = 48000
            else:
                # MP3
                codec_name = "libmp3lame"
                target_fmt = "fltp"
                set_bitrate = True
                if out_rate not in (8000, 11025, 12000, 16000, 22050, 24000, 32000, 44100, 48000):
                    out_rate = 44100

            resampler = av.AudioResampler(
                format=target_fmt,
                layout=out_layout,
                rate=out_rate,
            )

            cancelled = False
            open_kwargs: dict[str, Any] = {"mode": "w"}
            if mux_format:
                open_kwargs["format"] = mux_format

            out_path.parent.mkdir(parents=True, exist_ok=True)
            with av.open(str(out_path), **open_kwargs) as out_container:
                a_out = out_container.add_stream(codec_name, rate=out_rate)
                a_out.codec_context.layout = out_layout
                if set_bitrate:
                    a_out.codec_context.bit_rate = bitrate_bps
                if codec_opts:
                    a_out.codec_context.options = codec_opts

                last_emit = 0.0
                for frame in in_container.decode(a_in):
                    if cancel_ev.is_set():
                        cancelled = True
                        break
                    resampled = resampler.resample(frame)
                    if not isinstance(resampled, list):
                        resampled = [resampled] if resampled is not None else []
                    for rf in resampled:
                        rf.pts = None
                        for pkt in a_out.encode(rf):
                            out_container.mux(pkt)
                    now = time.monotonic()
                    if on_progress and duration > 0 and frame.time is not None and (now - last_emit) >= 0.2:
                        pct = int(min(98, round((float(frame.time) / duration) * 100)))
                        on_progress(pct)
                        last_emit = now

                if not cancelled:
                    for rf in resampler.resample(None) or []:
                        rf.pts = None
                        for pkt in a_out.encode(rf):
                            out_container.mux(pkt)
                    for pkt in a_out.encode(None):
                        out_container.mux(pkt)

            if cancelled:
                out_path.unlink(missing_ok=True)
                return {"ok": False, "cancelled": True, "error": "Отменено"}

        sz = out_path.stat().st_size
        return {
            "ok": True,
            "cancelled": False,
            "output_path": str(out_path),
            "output_dir": str(out_path.parent),
            "filename": out_path.name,
            "size_bytes": sz,
            "size_label": format_file_size(sz),
            "is_audio": True,
        }

    def start_audio_batch(
        self,
        files: list[str],
        options: dict[str, Any],
    ) -> dict[str, Any]:
        clean_files = [str(f).strip() for f in (files or []) if str(f).strip()]
        if not clean_files:
            return {"ok": False, "error": "Добавь хотя бы один аудио- или видеофайл"}

        opts = dict(options or {})
        output_mode_pre = str(opts.get("output_mode") or "same_dir")
        custom_dir_pre = str(opts.get("output_dir") or "").strip()
        if output_mode_pre == "custom_dir" and not custom_dir_pre:
            return {"ok": False, "error": "Выбери папку вывода"}

        with self._lock:
            if self._audio_running:
                return {"ok": False, "error": "Конвертация аудио уже выполняется"}
            self._audio_running = True
            self._audio_cancel = threading.Event()
            cancel_ev = self._audio_cancel

        def _worker() -> None:
            completed = 0
            failed = 0
            cancelled = False
            results: list[dict[str, Any]] = []
            last_out_dir = ""
            total = len(clean_files)
            fatal_error = ""
            viewer = self._viewer()

            try:
                req_fmt = str(opts.get("output_format") or "MP3").upper()
                bitrate_kbps = int(opts.get("bitrate_kbps") or opts.get("bitrate_k") or 192)
                sample_rate = int(opts.get("sample_rate", 0) or 0)
                channels = int(opts.get("channels", 0) or 0)
                wav_bits = int(opts.get("wav_bits", 16) or 16)
                output_mode = str(opts.get("output_mode") or "same_dir")
                raw_suffix = opts.get("suffix")
                if raw_suffix is None:
                    suffix = "_conv" if output_mode != "custom_dir" else ""
                else:
                    suffix = str(raw_suffix)
                custom_dir_raw = str(opts.get("output_dir") or "").strip()
                ext = _audio_format_ext(req_fmt)

                for idx, raw_path in enumerate(clean_files):
                    if cancel_ev.is_set():
                        cancelled = True
                        break
                    src = Path(raw_path)
                    self._api._emit(
                        "converter_audio_progress",
                        {
                            "done": idx,
                            "total": total,
                            "file_index": idx,
                            "file_path": raw_path,
                            "file_status": "processing",
                            "percent": int(round((idx / total) * 100)),
                            "message": f"Кодирование ({idx + 1}/{total}): {src.name}",
                        },
                    )
                    try:
                        if not src.is_file():
                            raise FileNotFoundError(f"Файл не найден: {src.name}")
                        if output_mode == "custom_dir" and custom_dir_raw:
                            out_dir = Path(custom_dir_raw)
                        else:
                            out_dir = src.parent
                        out_dir.mkdir(parents=True, exist_ok=True)
                        last_out_dir = str(out_dir)

                        clean_suffix = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", suffix).strip().strip(".")
                        if suffix.startswith("_") and clean_suffix and not clean_suffix.startswith("_"):
                            clean_suffix = f"_{clean_suffix}"
                        candidate = out_dir / f"{src.stem}{clean_suffix}{ext}"
                        if candidate.resolve() == src.resolve():
                            candidate = out_dir / f"{src.stem}_out{ext}"
                        out_path = _unique_output_path(candidate)

                        res = self._transcode_audio_file(
                            src_path=src,
                            out_path=out_path,
                            fmt=req_fmt,
                            bitrate_kbps=bitrate_kbps,
                            sample_rate=sample_rate,
                            channels=channels,
                            wav_bits=wav_bits,
                            cancel_ev=cancel_ev,
                            on_progress=lambda pct, i=idx, s=src: self._api._emit(
                                "converter_audio_progress",
                                {
                                    "done": i,
                                    "total": total,
                                    "file_index": i,
                                    "file_path": raw_path,
                                    "file_status": "processing",
                                    "percent": int(round(((i + pct / 100.0) / total) * 100)),
                                    "message": f"Кодирование ({i + 1}/{total}): {s.name} ({pct}%)",
                                },
                            ),
                        )
                        if res.get("cancelled"):
                            cancelled = True
                            break
                        if not res.get("ok"):
                            raise RuntimeError(str(res.get("error") or "Ошибка кодирования аудио"))

                        out_media_url = viewer.build_media_url(out_path) if viewer is not None else ""
                        completed += 1
                        item_res = {
                            "src": raw_path,
                            "out": str(out_path),
                            "status": "done",
                            "size_bytes": res["size_bytes"],
                            "size_label": res["size_label"],
                            "media_url": out_media_url,
                        }
                        results.append(item_res)
                        self._api._emit(
                            "converter_audio_progress",
                            {
                                "done": idx + 1,
                                "total": total,
                                "file_index": idx,
                                "file_path": raw_path,
                                "file_status": "done",
                                "output_path": str(out_path),
                                "size_bytes": res["size_bytes"],
                                "size_label": res["size_label"],
                                "out_media_url": out_media_url,
                                "percent": int(round(((idx + 1) / total) * 100)),
                                "message": f"Готово ({idx + 1}/{total}): {out_path.name}",
                            },
                        )
                    except Exception as exc:
                        failed += 1
                        err_msg = str(exc)
                        results.append({"src": raw_path, "status": "error", "error": err_msg})
                        self._api._emit(
                            "converter_audio_progress",
                            {
                                "done": idx + 1,
                                "total": total,
                                "file_index": idx,
                                "file_path": raw_path,
                                "file_status": "error",
                                "error": err_msg,
                                "percent": int(round(((idx + 1) / total) * 100)),
                                "message": f"Ошибка ({src.name}): {err_msg}",
                            },
                        )
            except Exception as exc:
                fatal_error = str(exc)
                failed = max(1, failed)
            finally:
                with self._lock:
                    self._audio_running = False

            if completed > 0:
                stats_svc = getattr(self._api, "_stats", None)
                if stats_svc is not None:
                    try:
                        total_out_bytes = sum(
                            int(r.get("size_bytes") or 0)
                            for r in results
                            if r.get("status") == "done"
                        )
                        stats_svc.record_converter_audio(
                            completed,
                            output_bytes=total_out_bytes,
                        )
                    except Exception:
                        pass

            done_payload: dict[str, Any] = {
                "ok": (not cancelled and failed == 0 and not fatal_error),
                "cancelled": cancelled,
                "completed": completed,
                "failed": failed,
                "output_dir": last_out_dir,
                "results": results,
            }
            if fatal_error:
                done_payload["error"] = fatal_error
            self._api._emit("converter_audio_done", done_payload)

        self._audio_thread = threading.Thread(
            target=_worker, daemon=True, name="MultiTool-AudioBatch"
        )
        self._audio_thread.start()
        return {"ok": True}

    def cancel_audio_batch(self) -> dict[str, Any]:
        self._audio_cancel.set()
        return {"ok": True}

    # ------------------------------------------------------------------
    # Video & Sequence Source Inspection
    # ------------------------------------------------------------------
    def inspect_video_source(self, path_or_dir: str) -> dict[str, Any]:
        raw_s = str(path_or_dir or "").strip()
        if not raw_s:
            return {"ok": False, "error": "Путь не указан"}
        if is_unc_path(raw_s):
            return {"ok": False, "error": "Сетевые UNC-пути не поддерживаются"}
        p = Path(raw_s)
        if not p.exists():
            return {"ok": False, "error": f"Путь не найден: {path_or_dir}"}

        viewer = self._viewer()
        ext = p.suffix.lower()

        # Treat standalone animated GIF or video files as video source
        is_video_file = p.is_file() and (ext in VIDEO_EXTENSIONS or ext == ".gif")

        if not is_video_file and (p.is_dir() or ext in IMAGE_EXTENSIONS):
            seq = detect_sequence_in_folder(p)
            if not seq.get("ok"):
                return seq
            if not seq.get("has_sequence"):
                return {
                    "ok": False,
                    "error": "В папке не найдено изображений секвенции (PNG, JPG, EXR, TIFF, WebP).",
                }
            if viewer is not None:
                viewer.allow_dir(seq["folder"])
            frames_map = seq["frames_map"]
            sorted_keys = sorted(k for k in frames_map.keys() if frames_map[k]["size_bytes"] > 0)
            width = 0
            height = 0
            has_alpha = False
            for num in sorted_keys:
                item = frames_map[num]
                try:
                    m = probe_image_metadata(Path(item["path"]))
                    width = int(m.get("width") or 0)
                    height = int(m.get("height") or 0)
                    has_alpha = bool(m.get("has_alpha"))
                    break
                except Exception:
                    continue

            preview_frames: list[dict[str, Any]] = []
            if viewer is not None and sorted_keys:
                sample_count = min(48, len(sorted_keys))
                if sample_count == 1:
                    sample_indices = [0]
                else:
                    sample_indices = sorted(
                        set(int(round(i * (len(sorted_keys) - 1) / (sample_count - 1))) for i in range(sample_count))
                    )
                for si in sample_indices:
                    fnum = sorted_keys[si]
                    fpath = frames_map[fnum]["path"]
                    preview_frames.append(
                        {
                            "frame": fnum,
                            "url": viewer.build_image_url(fpath, max_side=960),
                        }
                    )

            base_name = sanitize_filename(
                seq["prefix"].rstrip("_- ") or Path(seq["folder"]).name or "sequence"
            )
            return {
                "ok": True,
                "source_type": "sequence",
                "path": seq["folder"],
                "name": Path(seq["folder"]).name,
                "suggested_name": base_name,
                "format": seq["format"],
                "width": width,
                "height": height,
                "has_alpha": has_alpha,
                "has_audio": False,
                "frame_count": seq["found_count"],
                "frame_start": seq["frame_start"],
                "frame_end": seq["frame_end"],
                "missing_count": len(seq["missing_frames"]),
                "missing_ranges": seq["missing_ranges"],
                "size_label": seq["total_size_label"],
                "poster_url": preview_frames[0]["url"] if preview_frames else "",
                "preview_frames": preview_frames,
            }

        if is_video_file:
            try:
                with av.open(str(p)) as container:
                    v_stream = next((s for s in container.streams if s.type == "video"), None)
                    a_stream = next((s for s in container.streams if s.type == "audio"), None)
                    width = int(v_stream.codec_context.width) if v_stream else 0
                    height = int(v_stream.codec_context.height) if v_stream else 0
                    fps = 24.0
                    if v_stream and v_stream.average_rate:
                        fps = round(float(v_stream.average_rate), 3)
                    duration = 0.0
                    if container.duration:
                        duration = round(float(container.duration) / av.time_base, 2)
                    elif v_stream and v_stream.duration and v_stream.time_base:
                        duration = round(float(v_stream.duration * v_stream.time_base), 2)
                    pix_fmt = str(v_stream.codec_context.pix_fmt or "") if v_stream else ""
                    alpha_meta = str(v_stream.metadata.get("alpha_mode") or "") if v_stream else ""
                    has_alpha = (
                        ("a" in pix_fmt and not pix_fmt.startswith("gray"))
                        or alpha_meta == "1"
                    )
                    codec_name = str(v_stream.codec_context.name or "") if v_stream else ""
                    frame_count = int(v_stream.frames or 0) if v_stream else 0
                    if frame_count <= 0 and duration > 0 and fps > 0:
                        frame_count = max(1, int(round(duration * fps)))
                sz = p.stat().st_size
                media_url = viewer.build_media_url(p) if viewer is not None else ""
                poster_url = (
                    viewer.build_image_url(p, max_side=960)
                    if (viewer is not None and ext == ".gif")
                    else (viewer.build_video_frame_url(p, t_sec=0.0, max_side=960) if viewer is not None else "")
                )
                mid_poster_url = (
                    viewer.build_video_frame_url(p, t_sec=round(duration * 0.25, 2), max_side=960)
                    if (viewer is not None and ext != ".gif" and duration > 1.0)
                    else poster_url
                )
                return {
                    "ok": True,
                    "source_type": "video",
                    "path": str(p),
                    "name": p.name,
                    "suggested_name": sanitize_filename(p.stem),
                    "format": codec_name.upper() or p.suffix.lstrip(".").upper(),
                    "ext": ext.lstrip(".").upper(),
                    "width": width,
                    "height": height,
                    "fps": fps,
                    "duration": duration,
                    "frame_count": frame_count,
                    "has_alpha": has_alpha,
                    "has_audio": a_stream is not None,
                    "size_bytes": sz,
                    "size_label": format_file_size(sz),
                    "media_url": media_url,
                    "poster_url": poster_url,
                    "mid_poster_url": mid_poster_url,
                }
            except Exception as exc:
                return {"ok": False, "error": f"Не удалось прочитать видеофайл: {exc}"}

        return {"ok": False, "error": "Выбери папку с секвенцией кадров или видеофайл (MP4, MOV, MKV, AVI, WebM, GIF)."}

    # ------------------------------------------------------------------
    # Video / Sequence Encoding & Audio Extraction
    # ------------------------------------------------------------------
    def start_video_job(self, options: dict[str, Any]) -> dict[str, Any]:
        source_path = str((options or {}).get("source_path") or "").strip()
        if not source_path:
            return {"ok": False, "error": "Сначала выбери папку с секвенцией или видеофайл"}

        with self._lock:
            if self._video_running:
                return {"ok": False, "error": "Сборка или конвертация видео уже запущена"}
            self._video_running = True
            self._video_cancel = threading.Event()
            cancel_ev = self._video_cancel

        opts = dict(options or {})

        def _worker() -> None:
            t0 = time.monotonic()
            res: dict[str, Any]
            try:
                res = self._run_video_job_sync(opts, cancel_ev, t0)
            except Exception as exc:
                res = {
                    "ok": False,
                    "cancelled": cancel_ev.is_set(),
                    "error": str(exc),
                }
            finally:
                with self._lock:
                    self._video_running = False
            if res.get("ok"):
                stats_svc = getattr(self._api, "_stats", None)
                if stats_svc is not None:
                    try:
                        stats_svc.record_converter_video(
                            output_bytes=int(res.get("size_bytes") or 0),
                            elapsed_sec=float(res.get("elapsed") or (time.monotonic() - t0)),
                            is_audio=bool(res.get("is_audio")),
                        )
                    except Exception:
                        pass
            self._api._emit("converter_video_done", res)

        self._video_thread = threading.Thread(
            target=_worker, daemon=True, name="MultiTool-VideoEncode"
        )
        self._video_thread.start()
        return {"ok": True}

    def cancel_video_job(self) -> dict[str, Any]:
        self._video_cancel.set()
        return {"ok": True}

    def _emit_video_progress(
        self,
        done: int,
        total: int,
        message: str,
        t0: float,
    ) -> None:
        pct = int(min(99, round((done / max(1, total)) * 100))) if total > 0 else 0
        self._api._emit(
            "converter_video_progress",
            {
                "done_frames": done,
                "total_frames": total,
                "percent": pct,
                "message": message,
                "elapsed": round(time.monotonic() - t0, 1),
            },
        )

    def _run_video_job_sync(
        self,
        opts: dict[str, Any],
        cancel_ev: threading.Event,
        t0: float,
    ) -> dict[str, Any]:
        source_path = Path(str(opts.get("source_path") or "").strip())
        preset = str(opts.get("preset") or "mp4_h264")
        fps = max(1, min(120, int(opts.get("fps", 24) or 24)))
        crf = max(0, min(51, int(opts.get("crf", 20) or 20)))
        use_target_size = bool(opts.get("use_target_size", False))
        target_size_mb = max(1.0, float(opts.get("target_size_mb", 20) or 20))
        gif_fps = max(1, min(30, int(opts.get("gif_fps", 15) or 15)))
        gif_width = max(0, min(1920, int(opts.get("gif_width", 480) or 0)))
        max_height = max(0, min(4320, int(opts.get("max_height", 0) or 0)))
        mute_audio = bool(opts.get("mute_audio", False))
        audio_bitrate_kbps = int(opts.get("audio_bitrate_kbps") or opts.get("audio_bitrate_k") or 192)
        tone_map = str(opts.get("tone_map") or "reinhard")

        src_info = self.inspect_video_source(str(source_path))
        if not src_info.get("ok"):
            return {"ok": False, "error": str(src_info.get("error") or "Ошибка источника")}

        source_type = src_info["source_type"]
        if preset in _AUDIO_EXTRACT_PRESETS:
            if source_type != "video":
                return {"ok": False, "error": "Извлечение аудио доступно только для видеофайлов"}
            if not src_info.get("has_audio"):
                return {"ok": False, "error": "В выбранном видеофайле нет аудиодорожки"}

        out_dir_str = str(opts.get("output_dir") or "").strip()
        if out_dir_str:
            out_dir = Path(out_dir_str)
        elif source_type == "sequence":
            out_dir = source_path if source_path.is_dir() else source_path.parent
        else:
            out_dir = source_path.parent
        out_dir.mkdir(parents=True, exist_ok=True)

        ext_map = {
            "mp4_h264": ".mp4",
            "mp4_h265": ".mp4",
            "mp4_av1": ".mp4",
            "mkv_h264": ".mkv",
            "mkv_h265": ".mkv",
            "mov_h264": ".mov",
            "prores_422_hq": ".mov",
            "prores_4444": ".mov",
            "webm_vp9": ".webm",
            "webm_av1": ".webm",
            "avi_mpeg4": ".avi",
            "gif": ".gif",
            "webp_anim": ".webp",
            "audio_wav": ".wav",
            "audio_mp3": ".mp3",
            "audio_flac": ".flac",
            "audio_m4a": ".m4a",
            "audio_aac": ".aac",
            "audio_ogg": ".ogg",
            "audio_opus": ".opus",
        }
        suffix_map = {
            "mp4_h264": "_h264",
            "mp4_h265": "_h265",
            "mp4_av1": "_av1",
            "mkv_h264": "_mkv",
            "mkv_h265": "_h265",
            "mov_h264": "_mov",
            "prores_422_hq": "_prores422hq",
            "prores_4444": "_prores4444",
            "webm_vp9": "_vp9",
            "webm_av1": "_av1",
            "avi_mpeg4": "_avi",
            "gif": "",
            "webp_anim": "_anim",
            "audio_wav": "_audio",
            "audio_mp3": "_audio",
            "audio_flac": "_audio",
            "audio_m4a": "_audio",
            "audio_aac": "_audio",
            "audio_ogg": "_audio",
            "audio_opus": "_audio",
        }
        out_ext = ext_map.get(preset, ".mp4")
        raw_name = str(opts.get("output_name") or "").strip()
        if raw_name:
            base_stem = sanitize_filename(Path(raw_name).stem)
        else:
            base_stem = f"{src_info.get('suggested_name') or 'output'}{suffix_map.get(preset, '')}"

        out_path = _unique_output_path(out_dir / f"{base_stem}{out_ext}")
        viewer = self._viewer()

        try:
            if preset in _AUDIO_EXTRACT_PRESETS:
                audio_fmt = _AUDIO_EXTRACT_PRESETS[preset]
                self._emit_video_progress(0, 100, f"Извлекаю аудио ({audio_fmt})...", t0)
                res = self._transcode_audio_file(
                    src_path=source_path,
                    out_path=out_path,
                    fmt=audio_fmt,
                    bitrate_kbps=audio_bitrate_kbps,
                    duration=float(src_info.get("duration") or 0.0),
                    cancel_ev=cancel_ev,
                    on_progress=lambda pct: self._emit_video_progress(
                        pct, 100, f"Извлечение аудио ({pct}%)...", t0
                    ),
                )
                if res.get("ok"):
                    res["preset"] = preset
                    res["elapsed"] = round(time.monotonic() - t0, 1)
                    if viewer is not None:
                        res["media_url"] = viewer.build_media_url(out_path)
                return res

            if preset in ("gif", "webp_anim"):
                return self._encode_animated_image(
                    source_path=source_path,
                    source_type=source_type,
                    out_path=out_path,
                    preset=preset,
                    seq_fps=fps,
                    anim_fps=gif_fps,
                    anim_width=gif_width,
                    tone_map=tone_map,
                    cancel_ev=cancel_ev,
                    t0=t0,
                )

            return self._encode_video(
                source_path=source_path,
                source_type=source_type,
                src_info=src_info,
                out_path=out_path,
                preset=preset,
                fps=fps,
                crf=crf,
                use_target_size=use_target_size,
                target_size_mb=target_size_mb,
                max_height=max_height,
                mute_audio=mute_audio,
                tone_map=tone_map,
                cancel_ev=cancel_ev,
                t0=t0,
            )
        except Exception:
            try:
                if out_path.exists():
                    out_path.unlink(missing_ok=True)
            except Exception:
                pass
            raise

    def _iter_source_pil_frames(
        self,
        source_path: Path,
        source_type: str,
        tone_map: str,
    ) -> tuple[int, float, _FrameSourceIterator]:
        """Return (total_frames, source_fps, closeable_iterator_of_pil_images)."""
        it = _FrameSourceIterator(source_path, source_type, tone_map)
        return it.total_frames, it.source_fps, it

    def _encode_gif(
        self,
        *,
        source_path: Path,
        source_type: str,
        out_path: Path,
        seq_fps: int,
        gif_fps: int,
        gif_width: int,
        tone_map: str,
        cancel_ev: threading.Event,
        t0: float,
    ) -> dict[str, Any]:
        return self._encode_animated_image(
            source_path=source_path,
            source_type=source_type,
            out_path=out_path,
            preset="gif",
            seq_fps=seq_fps,
            anim_fps=gif_fps,
            anim_width=gif_width,
            tone_map=tone_map,
            cancel_ev=cancel_ev,
            t0=t0,
        )

    def _encode_animated_image(
        self,
        *,
        source_path: Path,
        source_type: str,
        out_path: Path,
        preset: str,
        seq_fps: int,
        anim_fps: int,
        anim_width: int,
        tone_map: str,
        cancel_ev: threading.Event,
        t0: float,
    ) -> dict[str, Any]:
        total_src, src_fps, gen = self._iter_source_pil_frames(source_path, source_type, tone_map)
        effective_src_fps = float(seq_fps) if source_type == "sequence" else (src_fps or float(seq_fps))
        stride = max(1.0, effective_src_fps / float(anim_fps))
        is_webp = preset == "webp_anim"
        label = "WebP" if is_webp else "GIF"

        frames_out: list[Image.Image] = []
        buffered_bytes = 0
        max_anim_frames = 600
        max_anim_ram_bytes = 512 * 1024 * 1024  # 512 MB cap to prevent OOM on long HD videos
        next_pick = 0.0
        idx = 0
        self._emit_video_progress(0, max(1, total_src), f"Подготовка кадров для {label}...", t0)

        try:
            for img in gen:
                if cancel_ev.is_set():
                    return {"ok": False, "cancelled": True, "error": "Отменено"}
                if idx + 1e-6 >= next_pick:
                    next_pick += stride
                    w, h = img.size
                    if anim_width > 0 and w > anim_width:
                        nh = max(1, int(round(h * (anim_width / float(w)))))
                        img = img.resize((anim_width, nh), Image.Resampling.LANCZOS)
                        w, h = img.size
                    bpp = 4 if is_webp else 1
                    est_frame_bytes = int(w) * int(h) * bpp
                    if len(frames_out) >= max_anim_frames or (buffered_bytes + est_frame_bytes) > max_anim_ram_bytes:
                        return {
                            "ok": False,
                            "error": (
                                f"Анимация {label} превышает лимит памяти (макс. {max_anim_frames} кадров / 512 МБ RAM). "
                                "Уменьши ширину кадра или FPS, либо выбери видеоформат MP4/WebM."
                            ),
                        }
                    if is_webp:
                        frames_out.append(img.convert("RGBA"))
                    else:
                        rgb = _flatten_rgb(img)
                        pal = rgb.quantize(
                            colors=256,
                            method=Image.Quantize.MEDIANCUT,
                            dither=Image.Dither.FLOYDSTEINBERG,
                        )
                        frames_out.append(pal)
                    buffered_bytes += est_frame_bytes
                idx += 1
                if idx % 4 == 0 or (total_src > 0 and idx == total_src):
                    self._emit_video_progress(
                        idx,
                        max(idx, total_src),
                        f"Сборка {label}: кадр {idx}/{max(idx, total_src)}",
                        t0,
                    )
        finally:
            gen.close()

        if not frames_out:
            return {"ok": False, "error": f"Не найдено кадров для создания {label}"}

        duration_ms = max(20, int(round(1000.0 / float(anim_fps))))
        try:
            if is_webp:
                frames_out[0].save(
                    out_path,
                    format="WEBP",
                    save_all=True,
                    append_images=frames_out[1:],
                    duration=duration_ms,
                    loop=0,
                    quality=85,
                    method=4,
                )
            else:
                frames_out[0].save(
                    out_path,
                    format="GIF",
                    save_all=True,
                    append_images=frames_out[1:],
                    optimize=True,
                    duration=duration_ms,
                    loop=0,
                )
        finally:
            for fr in frames_out:
                try:
                    fr.close()
                except Exception:
                    pass
            frames_out.clear()
        sz = out_path.stat().st_size
        viewer = self._viewer()
        return {
            "ok": True,
            "cancelled": False,
            "output_path": str(out_path),
            "output_dir": str(out_path.parent),
            "filename": out_path.name,
            "size_bytes": sz,
            "size_label": format_file_size(sz),
            "preset": preset,
            "is_audio": False,
            "poster_url": viewer.build_image_url(out_path, max_side=960) if viewer is not None else "",
            "elapsed": round(time.monotonic() - t0, 1),
        }

    def _encode_video(
        self,
        *,
        source_path: Path,
        source_type: str,
        src_info: dict[str, Any],
        out_path: Path,
        preset: str,
        fps: int,
        crf: int,
        use_target_size: bool,
        target_size_mb: float,
        max_height: int,
        mute_audio: bool,
        tone_map: str,
        cancel_ev: threading.Event,
        t0: float,
    ) -> dict[str, Any]:
        total_src, src_fps, gen = self._iter_source_pil_frames(source_path, source_type, tone_map)
        safe_src_fps = src_fps if (1.0 <= float(src_fps or 0.0) <= 240.0) else float(fps)
        out_fps_frac = (
            Fraction(int(fps), 1)
            if source_type == "sequence"
            else Fraction(safe_src_fps).limit_denominator(1001)
        )
        out_fps_float = float(out_fps_frac)
        est_duration = max(
            0.5,
            float(src_info.get("duration") or 0.0)
            if source_type == "video" and float(src_info.get("duration") or 0.0) > 0
            else (max(1, total_src) / max(1.0, out_fps_float)),
        )

        want_alpha = (
            preset == "prores_4444"
            or (preset == "webm_vp9" and bool(src_info.get("has_alpha")))
        )

        if preset in ("mp4_h264", "mkv_h264", "mov_h264"):
            codec_name = "libx264"
            pix_fmt = "yuv420p"
        elif preset in ("mp4_h265", "mkv_h265"):
            codec_name = "libx265"
            pix_fmt = "yuv420p"
        elif preset in ("mp4_av1", "webm_av1"):
            codec_name = "libsvtav1"
            pix_fmt = "yuv420p"
        elif preset == "prores_422_hq":
            codec_name = "prores_ks"
            pix_fmt = "yuv422p10le"
        elif preset == "prores_4444":
            codec_name = "prores_ks"
            pix_fmt = "yuva444p10le"
        elif preset == "webm_vp9":
            codec_name = "libvpx-vp9"
            pix_fmt = "yuva420p" if want_alpha else "yuv420p"
        elif preset == "avi_mpeg4":
            codec_name = "mpeg4"
            pix_fmt = "yuv420p"
        else:
            codec_name = "libx264"
            pix_fmt = "yuv420p"

        has_audio = (not mute_audio) and source_type == "video" and bool(src_info.get("has_audio"))
        audio_bitrate = 128_000 if has_audio else 0

        self._emit_video_progress(0, max(1, total_src), "Запуск кодирования видео...", t0)

        container_opts = (
            {"movflags": "+faststart"}
            if preset in ("mp4_h264", "mp4_h265", "mp4_av1", "mov_h264")
            else {}
        )
        out_container: Any = None
        in_aud: Any = None
        audio_iter = None
        audio_exhausted = False
        audio_last_time = 0.0
        audio_samples_seen = 0
        v_stream = None
        a_stream = None
        a_resampler = None
        target_w = 0
        target_h = 0
        encoded_count = 0
        cancelled = False

        def _pump_audio_until(target_sec: float) -> bool:
            nonlocal audio_exhausted, audio_last_time, audio_samples_seen, cancelled
            if audio_iter is None or audio_exhausted or a_stream is None or a_resampler is None:
                return True
            while audio_last_time <= target_sec:
                if cancel_ev.is_set():
                    cancelled = True
                    return False
                try:
                    af = next(audio_iter)
                except StopIteration:
                    audio_exhausted = True
                    break
                if af.time is not None:
                    audio_last_time = float(af.time)
                else:
                    rate = int(getattr(af, "sample_rate", 48000) or 48000)
                    audio_samples_seen += int(getattr(af, "samples", 0) or 0)
                    audio_last_time = audio_samples_seen / float(max(1, rate))
                res_list = a_resampler.resample(af)
                if not isinstance(res_list, list):
                    res_list = [res_list] if res_list is not None else []
                for rf in res_list:
                    rf.pts = None
                    for pkt in a_stream.encode(rf):
                        out_container.mux(pkt)
            return True

        try:
            out_container = av.open(str(out_path), mode="w", options=container_opts)

            if has_audio:
                in_aud = av.open(str(source_path))
                in_a_stream = next((s for s in in_aud.streams if s.type == "audio"), None)
                if in_a_stream is not None:
                    audio_iter = iter(in_aud.decode(in_a_stream))
                else:
                    has_audio = False

            for pil_img in gen:
                if cancel_ev.is_set():
                    cancelled = True
                    break

                if v_stream is None:
                    w, h = pil_img.size
                    if max_height > 0 and h > max_height:
                        scale = max_height / float(h)
                        w = max(2, int(round(w * scale)))
                        h = max_height
                    target_w = _make_even(w)
                    target_h = _make_even(h)

                    v_stream = out_container.add_stream(codec_name, rate=out_fps_frac)
                    v_ctx = v_stream.codec_context
                    v_ctx.width = target_w
                    v_ctx.height = target_h
                    v_ctx.pix_fmt = pix_fmt

                    target_v_bps = 0
                    if use_target_size and codec_name in (
                        "libx264",
                        "libx265",
                        "libsvtav1",
                        "libvpx-vp9",
                        "mpeg4",
                    ):
                        total_bits = target_size_mb * 8.0 * 1024.0 * 1024.0 * 0.92
                        target_v_bps = max(150_000, int((total_bits / est_duration) - audio_bitrate))

                    if codec_name == "libx264":
                        if target_v_bps > 0:
                            v_ctx.bit_rate = target_v_bps
                            v_ctx.options = {
                                "preset": "medium",
                                "maxrate": str(int(target_v_bps * 1.2)),
                                "bufsize": str(int(target_v_bps * 2.0)),
                            }
                        else:
                            v_ctx.options = {"crf": str(crf), "preset": "medium"}
                    elif codec_name == "libx265":
                        if target_v_bps > 0:
                            v_ctx.bit_rate = target_v_bps
                            v_ctx.options = {"preset": "medium"}
                        else:
                            hevc_crf = max(14, min(42, crf + 4))
                            v_ctx.options = {"crf": str(hevc_crf), "preset": "medium"}
                        if preset == "mp4_h265":
                            try:
                                v_ctx.codec_tag = "hvc1"
                            except Exception:
                                pass
                    elif codec_name == "libsvtav1":
                        if target_v_bps > 0:
                            v_ctx.bit_rate = target_v_bps
                            v_ctx.options = {"preset": "8"}
                        else:
                            av1_crf = max(18, min(50, crf + 10))
                            v_ctx.options = {"crf": str(av1_crf), "preset": "8"}
                    elif preset == "prores_422_hq":
                        v_ctx.options = {"profile": "3", "vendor": "apl0"}
                    elif preset == "prores_4444":
                        v_ctx.options = {"profile": "4", "alpha_bits": "16", "vendor": "apl0"}
                    elif preset == "webm_vp9":
                        if target_v_bps > 0:
                            v_ctx.bit_rate = target_v_bps
                            vp9_opts = {
                                "deadline": "good",
                                "cpu-used": "4",
                            }
                        else:
                            vp9_opts = {
                                "crf": str(max(15, min(45, crf + 8))),
                                "b": "0",
                                "deadline": "good",
                                "cpu-used": "4",
                            }
                        if want_alpha:
                            vp9_opts["auto-alt-ref"] = "0"
                        v_ctx.options = vp9_opts
                    elif codec_name == "mpeg4":
                        if target_v_bps > 0:
                            v_ctx.bit_rate = target_v_bps
                        else:
                            bps = max(500_000, int(6_000_000 * (22.0 / max(10.0, float(crf)))))
                            v_ctx.bit_rate = bps

                    if has_audio:
                        if preset in ("prores_422_hq", "prores_4444"):
                            a_stream = out_container.add_stream("pcm_s16le", rate=48000)
                            a_stream.codec_context.layout = "stereo"
                            a_resampler = av.AudioResampler(format="s16", layout="stereo", rate=48000)
                        elif preset in ("webm_vp9", "webm_av1"):
                            a_codec = "libopus" if "libopus" in av.codecs_available else "libvorbis"
                            a_stream = out_container.add_stream(a_codec, rate=48000)
                            a_stream.codec_context.layout = "stereo"
                            a_stream.codec_context.bit_rate = 128000
                            a_resampler = av.AudioResampler(format="fltp", layout="stereo", rate=48000)
                        elif preset == "avi_mpeg4":
                            a_stream = out_container.add_stream("libmp3lame", rate=44100)
                            a_stream.codec_context.layout = "stereo"
                            a_stream.codec_context.bit_rate = 192000
                            a_resampler = av.AudioResampler(format="fltp", layout="stereo", rate=44100)
                        else:
                            a_stream = out_container.add_stream("aac", rate=48000)
                            a_stream.codec_context.layout = "stereo"
                            a_stream.codec_context.bit_rate = 128000
                            a_resampler = av.AudioResampler(format="fltp", layout="stereo", rate=48000)

                if pil_img.size != (target_w, target_h):
                    pil_img = pil_img.resize((target_w, target_h), Image.Resampling.LANCZOS)

                if want_alpha:
                    rgba = pil_img.convert("RGBA")
                    av_frame = av.VideoFrame.from_ndarray(np.asarray(rgba, dtype=np.uint8), format="rgba")
                else:
                    rgb = _flatten_rgb(pil_img)
                    av_frame = av.VideoFrame.from_image(rgb)

                av_frame = av_frame.reformat(format=pix_fmt)
                for pkt in v_stream.encode(av_frame):
                    out_container.mux(pkt)

                encoded_count += 1
                if has_audio and not _pump_audio_until(encoded_count / max(1.0, out_fps_float)):
                    break

                if encoded_count % 3 == 0 or (total_src > 0 and encoded_count == total_src):
                    denom_total = max(encoded_count, total_src)
                    self._emit_video_progress(
                        encoded_count,
                        denom_total,
                        f"Кодирование: кадр {encoded_count}/{denom_total}",
                        t0,
                    )

            if not cancelled:
                if v_stream is not None:
                    for pkt in v_stream.encode(None):
                        out_container.mux(pkt)
                if has_audio and a_stream is not None and a_resampler is not None:
                    if _pump_audio_until(float("inf")):
                        for rf in a_resampler.resample(None) or []:
                            rf.pts = None
                            for pkt in a_stream.encode(rf):
                                out_container.mux(pkt)
                        for pkt in a_stream.encode(None):
                            out_container.mux(pkt)
        finally:
            gen.close()
            if in_aud is not None:
                try:
                    in_aud.close()
                except Exception:
                    pass
            if out_container is not None:
                try:
                    out_container.close()
                except Exception:
                    pass

        if cancelled:
            out_path.unlink(missing_ok=True)
            return {"ok": False, "cancelled": True, "error": "Отменено"}

        if encoded_count <= 0:
            out_path.unlink(missing_ok=True)
            return {"ok": False, "cancelled": False, "error": "Нет кадров для кодирования"}

        sz = out_path.stat().st_size
        viewer = self._viewer()
        return {
            "ok": True,
            "cancelled": False,
            "output_path": str(out_path),
            "output_dir": str(out_path.parent),
            "filename": out_path.name,
            "size_bytes": sz,
            "size_label": format_file_size(sz),
            "frames": encoded_count,
            "preset": preset,
            "is_audio": False,
            "media_url": viewer.build_media_url(out_path) if viewer is not None else "",
            "poster_url": viewer.build_video_frame_url(out_path, t_sec=0.0, max_side=960) if viewer is not None else "",
            "elapsed": round(time.monotonic() - t0, 1),
        }
