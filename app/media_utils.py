"""Shared image, EXR, sequence detection, and metadata utilities for Viewer and Converter."""
from __future__ import annotations

import math
import os
import re
from pathlib import Path
from typing import Any

import av
import numpy as np
from PIL import Image, ImageOps

# Allow valid high-res renders and 4x-upscaled 4K/16K textures (~268 MP)
Image.MAX_IMAGE_PIXELS = 300_000_000

SEQUENCE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".exr", ".hdr", ".tif", ".tiff", ".webp", ".avif", ".tga", ".bmp"}
IMAGE_EXTENSIONS = {
    ".png",
    ".jpg",
    ".jpeg",
    ".webp",
    ".avif",
    ".bmp",
    ".tif",
    ".tiff",
    ".exr",
    ".hdr",
    ".ico",
    ".tga",
    ".dds",
    ".psd",
    ".qoi",
    ".jp2",
    ".gif",
}
VIDEO_EXTENSIONS = {
    ".mp4",
    ".mkv",
    ".mov",
    ".avi",
    ".webm",
    ".m4v",
    ".flv",
    ".wmv",
    ".ts",
    ".mts",
    ".mpg",
    ".mpeg",
    ".3gp",
}
AUDIO_EXTENSIONS = {
    ".mp3",
    ".wav",
    ".ogg",
    ".flac",
    ".m4a",
    ".aac",
    ".wma",
    ".opus",
    ".aiff",
    ".aif",
    ".ac3",
    ".amr",
}

# Negative frame numbers are accepted only at stem start or right after a separator
# (e.g. '-0001.png', 'shot_-0001.png', 'shot--0001.png'), while 'shot-0001.png' parses as +1.
_FRAME_NEG_RE = re.compile(r"^(.*[\s_.\-]|)(-\d+)$")
_FRAME_POS_RE = re.compile(r"^(.*?)(\d+)$")
MAX_SEQUENCE_SLOTS = 20_000


def format_file_size(size_bytes: int) -> str:
    val = max(0, int(size_bytes))
    if val < 1024:
        return f"{val} Б"
    if val < 1024 * 1024:
        return f"{val / 1024:.1f} КБ"
    if val < 1024 * 1024 * 1024:
        return f"{val / (1024 * 1024):.2f} МБ"
    return f"{val / (1024 * 1024 * 1024):.2f} ГБ"


def format_frame_ranges(frames: list[int], step: int = 1) -> str:
    """Group sorted frame numbers into compact ranges like '12-15, 48'."""
    if not frames:
        return ""
    step = max(1, int(step))
    unique_sorted = sorted(set(int(f) for f in frames))
    ranges: list[tuple[int, int]] = []
    start = unique_sorted[0]
    prev = start
    for f in unique_sorted[1:]:
        if f - prev == step:
            prev = f
        else:
            ranges.append((start, prev))
            start = f
            prev = f
    ranges.append((start, prev))

    parts: list[str] = []
    for a, b in ranges:
        if a == b:
            parts.append(str(a))
        else:
            parts.append(f"{a}-{b}")
    return ", ".join(parts)


def parse_sequence_filename(filename: str) -> tuple[str, int, str, int] | None:
    """Parse '(prefix, frame_number, ext_lower, digit_width)' from a frame filename."""
    p = Path(filename)
    ext = p.suffix.lower()
    if ext not in SEQUENCE_EXTENSIONS:
        return None
    stem = p.stem
    m = _FRAME_NEG_RE.match(stem) or _FRAME_POS_RE.match(stem)
    if not m:
        return None
    prefix = m.group(1)
    num_str = m.group(2)
    try:
        frame_num = int(num_str)
    except ValueError:
        return None
    digit_width = len(num_str.lstrip("-"))
    return (prefix, frame_num, ext, digit_width)


def _linear_to_srgb_u8(arr: np.ndarray, *, tone_map: str = "reinhard") -> np.ndarray:
    """Convert float linear RGB(A) array to 8-bit sRGB numpy uint8 array."""
    data = np.nan_to_num(arr.astype(np.float32, copy=False), nan=0.0, posinf=65504.0, neginf=0.0)
    if data.ndim == 2:
        rgb = np.stack([data, data, data], axis=-1)
        alpha = None
    elif data.shape[2] >= 4:
        rgb = data[:, :, :3]
        alpha = np.clip(data[:, :, 3], 0.0, 1.0)
    else:
        rgb = data[:, :, :3]
        alpha = None

    rgb = np.maximum(rgb, 0.0)
    if tone_map == "reinhard":
        # Smooth Reinhard tone mapping preserves HDR highlights without harsh clipping
        rgb = rgb / (1.0 + rgb)
    else:
        rgb = np.clip(rgb, 0.0, 1.0)

    # Standard IEC 61966-2-1 linear -> sRGB transfer function
    srgb = np.where(
        rgb <= 0.0031308,
        rgb * 12.92,
        1.055 * np.power(np.maximum(rgb, 0.0031308), 1.0 / 2.4) - 0.055,
    )
    rgb_u8 = np.clip(np.rint(srgb * 255.0), 0, 255).astype(np.uint8)

    if alpha is not None:
        a_u8 = np.clip(np.rint(alpha * 255.0), 0, 255).astype(np.uint8)
        return np.concatenate([rgb_u8, a_u8[:, :, None]], axis=-1)
    return rgb_u8


def decode_exr_to_pil(path: Path, *, tone_map: str = "reinhard") -> tuple[Image.Image, dict[str, Any]]:
    """Decode an OpenEXR or Radiance HDR file via PyAV and apply linear->sRGB tone mapping."""
    fmt_label = "HDR" if path.suffix.lower() == ".hdr" else "EXR"
    with av.open(str(path)) as container:
        stream = next((s for s in container.streams if s.type == "video"), None)
        if stream is None:
            raise ValueError(f"В файле {fmt_label} не найден видеопоток")
        frame = None
        for f in container.decode(stream):
            frame = f
            break
        if frame is None:
            raise ValueError(f"Не удалось декодировать кадр {fmt_label}")

        fmt_name = str(frame.format.name or "")
        has_alpha = "a" in fmt_name and fmt_name not in ("gray", "grayf32le", "gray16le")

        # Extract float planes directly when available to preserve HDR range > 1.0
        if fmt_name in ("gbrpf32le", "gbrapf32le"):
            # PyAV planar float32 order is G, B, R [, A]
            w, h = frame.width, frame.height
            planes = []
            for p_idx in range(len(frame.planes)):
                plane = frame.planes[p_idx]
                row_floats = plane.line_size // 4
                buf = np.frombuffer(plane, dtype=np.float32)
                arr2d = buf[: h * row_floats].reshape((h, row_floats))[:, :w]
                planes.append(arr2d)
            if len(planes) >= 4:
                rgba_f = np.stack([planes[2], planes[0], planes[1], planes[3]], axis=-1)
            elif len(planes) == 3:
                rgba_f = np.stack([planes[2], planes[0], planes[1]], axis=-1)
            else:
                rgba_f = planes[0]
            u8 = _linear_to_srgb_u8(rgba_f, tone_map=tone_map)
            mode = "RGBA" if u8.ndim == 3 and u8.shape[2] == 4 else "RGB"
            img = Image.fromarray(u8, mode=mode)
            return img, {"format": fmt_label, "has_alpha": mode == "RGBA", "source_pix_fmt": fmt_name}

        if fmt_name == "grayf32le":
            w, h = frame.width, frame.height
            plane = frame.planes[0]
            row_floats = plane.line_size // 4
            buf = np.frombuffer(plane, dtype=np.float32)
            arr2d = buf[: h * row_floats].reshape((h, row_floats))[:, :w]
            u8 = _linear_to_srgb_u8(arr2d, tone_map=tone_map)
            img = Image.fromarray(u8, mode="RGB")
            return img, {"format": fmt_label, "has_alpha": False, "source_pix_fmt": fmt_name}

        # Fallback for 16-bit integer or other EXR/HDR layouts
        target_fmt = "rgba" if has_alpha else "rgb24"
        arr = frame.to_ndarray(format=target_fmt)
        mode = "RGBA" if has_alpha else "RGB"
        img = Image.fromarray(arr, mode=mode)
        return img, {"format": fmt_label, "has_alpha": has_alpha, "source_pix_fmt": fmt_name}


def load_image_pil(
    path: Path,
    *,
    max_side: int | None = None,
    tone_map: str = "reinhard",
) -> tuple[Image.Image, dict[str, Any]]:
    """Load PNG/JPG/WebP/AVIF/BMP/TIFF/TGA/DDS/PSD/ICO/GIF/QOI/EXR/HDR into RGB or RGBA PIL Image."""
    ext = path.suffix.lower()
    st_size = path.stat().st_size

    if ext in (".exr", ".hdr"):
        img, extra = decode_exr_to_pil(path, tone_map=tone_map)
        orig_w, orig_h = img.size
        meta = {
            "width": orig_w,
            "height": orig_h,
            "format": str(extra.get("format") or "EXR"),
            "mode": img.mode,
            "has_alpha": bool(extra.get("has_alpha")),
            "size_bytes": st_size,
            "size_label": format_file_size(st_size),
        }
    else:
        with Image.open(path) as raw_img:
            fmt = str(raw_img.format or ext.lstrip(".").upper())
            img = ImageOps.exif_transpose(raw_img)
            img.load()
        orig_w, orig_h = img.size
        has_alpha = (
            img.mode in ("RGBA", "LA", "PA", "RGBa", "La")
            or (img.mode == "P" and "transparency" in img.info)
        )
        if img.mode in ("I;16", "I;16B", "I;16L", "I", "F"):
            arr = np.asarray(img, dtype=np.float32)
            mx = float(arr.max()) if arr.size else 1.0
            if img.mode == "F":
                u8 = _linear_to_srgb_u8(arr, tone_map=tone_map)
                img = Image.fromarray(u8, mode="RGB")
            elif img.mode in ("I;16", "I;16B", "I;16L"):
                u8 = np.clip(np.rint((arr / 65535.0) * 255.0), 0, 255).astype(np.uint8)
                img = Image.fromarray(u8, mode="L").convert("RGB")
            else:
                denom = 65535.0 if mx > 255.0 else 255.0
                u8 = np.clip(np.rint((arr / max(1.0, denom)) * 255.0), 0, 255).astype(np.uint8)
                img = Image.fromarray(u8, mode="L").convert("RGB")
            has_alpha = False
        elif has_alpha:
            img = img.convert("RGBA")
        else:
            img = img.convert("RGB")
        meta = {
            "width": orig_w,
            "height": orig_h,
            "format": fmt,
            "mode": img.mode,
            "has_alpha": has_alpha,
            "size_bytes": st_size,
            "size_label": format_file_size(st_size),
        }

    if max_side and max_side > 0:
        w, h = img.size
        longest = max(w, h)
        if longest > max_side:
            scale = max_side / float(longest)
            nw = max(1, int(round(w * scale)))
            nh = max(1, int(round(h * scale)))
            img = img.resize((nw, nh), Image.Resampling.LANCZOS)

    return img, meta


def probe_image_metadata(path: Path) -> dict[str, Any]:
    """Quick metadata lookup without full decode when possible (falls back to PyAV for EXR/HDR)."""
    ext = path.suffix.lower()
    st_size = path.stat().st_size
    if ext in (".exr", ".hdr"):
        fmt_label = "HDR" if ext == ".hdr" else "EXR"
        with av.open(str(path)) as container:
            stream = next((s for s in container.streams if s.type == "video"), None)
            if stream is None:
                raise ValueError(f"Не удалось прочитать заголовок {fmt_label}")
            w = int(stream.codec_context.width or 0)
            h = int(stream.codec_context.height or 0)
            pix = str(stream.codec_context.pix_fmt or "")
            if w <= 0 or h <= 0:
                for f in container.decode(stream):
                    w, h = f.width, f.height
                    pix = str(f.format.name or pix)
                    break
            has_alpha = "a" in pix and pix not in ("gray", "grayf32le", "gray16le")
            return {
                "path": str(path),
                "name": path.name,
                "width": w,
                "height": h,
                "format": fmt_label,
                "is_hdr": True,
                "has_alpha": has_alpha,
                "is_animated": False,
                "n_frames": 1,
                "size_bytes": st_size,
                "size_label": format_file_size(st_size),
            }

    with Image.open(path) as img:
        w, h = img.size
        try:
            orient = img.getexif().get(274)
            if orient in (5, 6, 7, 8):
                w, h = h, w
        except Exception:
            pass
        fmt = str(img.format or ext.lstrip(".").upper())
        has_alpha = (
            img.mode in ("RGBA", "LA", "PA", "RGBa", "La")
            or (img.mode == "P" and "transparency" in img.info)
        )
        n_frames = int(getattr(img, "n_frames", 1) or 1)
        is_animated = bool(getattr(img, "is_animated", False) and n_frames > 1)
        return {
            "path": str(path),
            "name": path.name,
            "width": w,
            "height": h,
            "format": fmt,
            "is_hdr": False,
            "has_alpha": has_alpha,
            "is_animated": is_animated,
            "n_frames": n_frames,
            "size_bytes": st_size,
            "size_label": format_file_size(st_size),
        }


def detect_sequence_in_folder(
    path_or_dir: str | Path,
    *,
    preferred_prefix: str = "",
) -> dict[str, Any]:
    """Detect an image sequence from either a folder path or a single frame file path."""
    raw_str = str(path_or_dir or "").strip()
    if not raw_str:
        return {"ok": False, "error": "Путь не указан"}
    from .system_utils import is_unc_path

    if is_unc_path(raw_str):
        return {"ok": False, "error": "Сетевые UNC-пути не поддерживаются"}
    target = Path(raw_str)
    selected_file: Path | None = None
    if target.is_file():
        selected_file = target
        folder = target.parent
    elif target.is_dir():
        folder = target
    else:
        return {"ok": False, "error": f"Путь не найден: {path_or_dir}"}

    # Group candidate files by (prefix_lower, ext_lower)
    groups: dict[tuple[str, str], dict[str, Any]] = {}
    selected_group_key: tuple[str, str] | None = None

    if selected_file is not None:
        parsed = parse_sequence_filename(selected_file.name)
        if parsed is None:
            return {"ok": False, "error": f"Файл «{selected_file.name}» не похож на кадр секвенции с номером"}
        selected_group_key = (parsed[0].lower(), parsed[2])

    try:
        with os.scandir(folder) as it:
            for entry in it:
                try:
                    if not entry.is_file(follow_symlinks=False):
                        continue
                    parsed = parse_sequence_filename(entry.name)
                    if parsed is None:
                        continue
                    prefix, frame_num, ext, width = parsed
                    key = (prefix.lower(), ext)
                    grp = groups.get(key)
                    if grp is None:
                        grp = {
                            "prefix": prefix,
                            "ext": ext,
                            "digit_width": width,
                            "frames": {},
                        }
                        groups[key] = grp
                    st = entry.stat(follow_symlinks=False)
                    grp["digit_width"] = max(grp["digit_width"], width)
                    grp["frames"][frame_num] = {
                        "frame": frame_num,
                        "path": str(Path(entry.path)),
                        "filename": entry.name,
                        "size_bytes": int(st.st_size),
                    }
                except OSError:
                    continue
    except OSError as exc:
        return {"ok": False, "error": f"Не удалось прочитать папку: {exc}"}

    if not groups:
        return {
            "ok": True,
            "folder": str(folder),
            "has_sequence": False,
            "prefix": "",
            "ext": "",
            "format": "",
            "frame_start": 0,
            "frame_end": 0,
            "frame_step": 1,
            "frames_map": {},
            "found_count": 0,
            "missing_frames": [],
            "missing_ranges": "",
            "total_size_bytes": 0,
        }

    chosen_key: tuple[str, str] | None = None
    if selected_group_key and selected_group_key in groups:
        chosen_key = selected_group_key
    elif preferred_prefix:
        pref_low = preferred_prefix.lower()
        pref_matches = [
            (k, g)
            for k, g in groups.items()
            if k[0] == pref_low or k[0].startswith(pref_low)
        ]
        if pref_matches:
            pref_matches.sort(key=lambda item: len(item[1]["frames"]), reverse=True)
            chosen_key = pref_matches[0][0]

    if chosen_key is None:
        chosen_key = max(groups.keys(), key=lambda k: len(groups[k]["frames"]))

    grp = groups[chosen_key]
    frames_map: dict[int, dict[str, Any]] = grp["frames"]
    sorted_nums = sorted(frames_map.keys())
    f_start = sorted_nums[0]
    f_end = sorted_nums[-1]

    # Infer frame step via GCD of frame deltas if > 1 frame (cap sanity)
    step = 1
    if len(sorted_nums) >= 2:
        diffs = [b - a for a, b in zip(sorted_nums, sorted_nums[1:]) if b > a]
        if diffs:
            g = diffs[0]
            for d in diffs[1:]:
                g = math.gcd(g, d)
            if 1 <= g <= 10:
                step = g

    expected_count = ((f_end - f_start) // step) + 1
    if expected_count > MAX_SEQUENCE_SLOTS:
        return {
            "ok": False,
            "error": (
                f"Слишком большой разрыв номеров кадров ({f_start}..{f_end}, шаг {step}: "
                f"{expected_count} слотов, максимум {MAX_SEQUENCE_SLOTS}). "
                "Проверь, нет ли в папке лишних файлов с похожим префиксом."
            ),
        }

    expected = list(range(f_start, f_end + 1, step))
    missing = [f for f in expected if f not in frames_map]
    total_size = sum(int(item["size_bytes"]) for item in frames_map.values())

    return {
        "ok": True,
        "folder": str(folder),
        "has_sequence": True,
        "prefix": grp["prefix"],
        "ext": grp["ext"],
        "format": grp["ext"].lstrip(".").upper(),
        "digit_width": grp["digit_width"],
        "frame_start": f_start,
        "frame_end": f_end,
        "frame_step": step,
        "frames_map": frames_map,
        "found_count": len(frames_map),
        "expected_count": len(expected),
        "missing_frames": missing,
        "missing_ranges": format_frame_ranges(missing, step=step),
        "total_size_bytes": total_size,
        "total_size_label": format_file_size(total_size),
    }
