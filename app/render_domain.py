"""Shared domain constants, validation helpers, ETA calculation, and render preview lookup."""
from __future__ import annotations

import math
import os
import re
import subprocess
import threading
import time
from pathlib import Path
from statistics import median
from typing import Any

from .config import sanitize_filename
from .media_utils import (
    MAX_SEQUENCE_SLOTS,
    SEQUENCE_EXTENSIONS,
    format_file_size,
    format_frame_ranges,
    parse_sequence_filename,
)

IMAGE_PREVIEW_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"}
EXTRA_RENDER_EXTS = {".exr", ".mp4", ".mkv", ".mov", ".avi"}
ALL_RENDER_EXTS = IMAGE_PREVIEW_EXTS | EXTRA_RENDER_EXTS

ENGINE_LABELS = {
    "keep": "Из проекта",
    "CYCLES": "Cycles",
    "EEVEE": "EEVEE",
}

DEVICE_LABELS = {
    "keep": "Из проекта",
    "GPU": "GPU",
    "CPU": "CPU",
}

FORMAT_LABELS = {
    "keep": "Из проекта",
    "PNG": "PNG",
    "JPEG": "JPEG",
    "OPEN_EXR": "OpenEXR",
    "FFMPEG_MP4": "MP4 (H.264)",
}

DENOISER_LABELS = {
    "AUTO": "Авто",
    "OPENIMAGEDENOISE": "OpenImageDenoise",
    "OPTIX": "OptiX",
}

AFTER_FINISH_LABELS = {
    "none": "Ничего",
    "sound": "Звук",
    "open_folder": "Открыть папку",
    "sleep": "Сон ПК",
    "restart": "Перезагрузка ПК",
    "shutdown": "Выключить ПК",
}

_VALID_ENGINES = {"keep", "CYCLES", "EEVEE"}
_VALID_DEVICES = {"keep", "GPU", "CPU"}
_VALID_DENOISERS = {"AUTO", "OPENIMAGEDENOISE", "OPTIX"}
_VALID_FORMATS = {"keep", "PNG", "JPEG", "OPEN_EXR", "FFMPEG_MP4"}
_VALID_AFTER_FINISH = {"none", "sound", "open_folder", "sleep", "restart", "shutdown"}
_TOOL_ID_RE = re.compile(r"^[a-z0-9_-]{1,32}$")
_VALID_LANGUAGES = {"auto", "ru", "en"}
_VALID_WHISPER_DEVICES = {"auto", "cuda", "cpu"}
_VALID_COMPUTE_TYPES = {"auto", "float16", "int8"}
_VALID_EXPORT_FORMATS = {"txt", "md", "srt"}
_VALID_HUD_POSITIONS = {"bottom", "top", "hidden"}
_VALID_TG_WHISPER_REPLY_MODES = {"text", "text_and_txt", "srt"}
_VALID_TG_WHISPER_DURING_RENDER = {"ask", "cpu", "defer"}
_VALID_TG_UPSCALE_MODELS = {"auto", "kandinsky_sr2_w4a8", "4x_ultrasharp", "realesrgan_x4_anime"}
_VALID_TG_UPSCALE_SCALES = {"2x", "4x"}
_VALID_TG_UPSCALE_FORMATS = {"PNG", "JPEG", "WEBP"}
_VALID_TG_UPSCALE_FACES = {"none", "codeformer", "gfpgan_v14"}
_VALID_TG_UPSCALE_DURING_RENDER = {"ask", "cpu", "defer"}


def no_window_flags() -> int:
    if os.name == "nt":
        return getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    return 0


def format_duration_ru(seconds: float) -> str:
    total = max(0, int(round(seconds)))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours} ч {minutes:02d} мин {secs:02d} сек"
    if minutes > 0:
        return f"{minutes} мин {secs:02d} сек"
    return f"{secs} сек"


def compute_render_eta(status: dict[str, Any]) -> float | None:
    if not status or not status.get("running") or status.get("paused"):
        return None
    last_ft = status.get("last_frame_time")
    if last_ft is None:
        return None
    try:
        ft = float(last_ft)
        if not math.isfinite(ft) or ft <= 0:
            return None
        rem = max(0, int(status.get("total_frames") or 0) - int(status.get("done_frames") or 0))
        if rem <= 0:
            return None
        return round(rem * ft, 1)
    except (TypeError, ValueError):
        return None


def _strict_int(val: Any) -> int:
    if isinstance(val, bool):
        raise TypeError("bool is not int")
    if isinstance(val, float) and not math.isfinite(val):
        raise ValueError("non-finite float")
    return int(val)


def _strict_float(val: Any) -> float:
    if isinstance(val, bool):
        raise TypeError("bool is not float")
    f = float(val)
    if not math.isfinite(f):
        raise ValueError("non-finite float")
    return f


def _to_bool(val: Any) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, str):
        return val.strip().lower() in ("1", "true", "yes", "on")
    return bool(val)


def sanitize_settings_patch(
    patch: dict[str, Any],
    *,
    allowed_keys: set[str] | None = None,
) -> dict[str, Any]:
    """Validate types and ranges of settings updates before persisting."""
    if not isinstance(patch, dict):
        return {}
    clean: dict[str, Any] = {}
    for key, val in patch.items():
        if allowed_keys is not None and key not in allowed_keys:
            continue
        try:
            if key == "active_tool":
                if val in ("render", "transcriber", "viewer", "converter", "upscaler"):
                    clean[key] = val
            elif key == "tab_order":
                if isinstance(val, list):
                    order: list[str] = []
                    seen_t: set[str] = set()
                    for item in val:
                        tid = str(item or "").strip().lower()
                        if tid and _TOOL_ID_RE.match(tid) and tid not in seen_t:
                            seen_t.add(tid)
                            order.append(tid)
                        if len(order) >= 32:
                            break
                    if order:
                        clean[key] = order
            elif key == "theme":
                s = str(val or "").strip()
                if s:
                    clean[key] = s
            elif key == "accent_color":
                s = str(val or "").strip()
                clean[key] = s if s else None
            elif key == "accent_shade":
                shade = _strict_int(val)
                if shade in (400, 500, 600):
                    clean[key] = shade
            elif key == "ui_scale":
                clean[key] = max(85, min(130, _strict_int(val)))
            elif key == "transcript_font_size":
                clean[key] = max(12, min(28, _strict_int(val)))
            elif key == "transcript_line_height":
                clean[key] = round(max(1.2, min(2.1, _strict_float(val))), 2)
            elif key in ("ui_font", "transcript_font"):
                clean[key] = str(val or "system").strip() or "system"
            elif key == "sidebar_width":
                clean[key] = max(190, min(560, _strict_int(val)))
            elif key == "settings_nav_width":
                clean[key] = max(150, min(320, _strict_int(val)))
            elif key == "conv_split_ratio":
                clean[key] = round(max(0.30, min(0.72, _strict_float(val))), 3)
            elif key == "render_log_height":
                clean[key] = max(110, min(560, _strict_int(val)))
            elif key == "up_preview_height":
                clean[key] = max(200, min(680, _strict_int(val)))
            elif key == "up_models_height":
                clean[key] = max(130, min(520, _strict_int(val)))
            elif key in (
                "sidebar_collapsed",
                "blender_path_custom",
                "output_base_dir_custom",
                "auto_subfolder_per_scene",
                "override_render_settings",
                "use_adaptive_sampling",
                "use_denoising",
                "telegram_enabled",
                "telegram_notify_each_scene",
                "telegram_notify_on_error",
                "telegram_remote_enabled",
                "telegram_notify_on_startup",
                "telegram_send_preview_on_scene",
                "autostart_windows",
                "start_minimized_to_tray",
                "close_to_tray",
                "save_dir_custom",
                "auto_save",
                "save_timestamps",
                "vad_filter",
                "diarization_enabled",
                "realtime_enabled",
                "replacements_enabled",
                "hotkey_enabled",
                "hotkey_auto_copy",
                "show_timestamps",
                "dictation_enabled",
                "dictation_sound_feedback",
                "dictation_restore_clipboard",
                "dictation_trailing_space",
                "dictation_save_to_history",
                "tg_whisper_enabled",
                "tg_whisper_diarize",
                "tg_whisper_save_history",
                "tg_upscale_enabled",
            ):
                clean[key] = _to_bool(val)
            elif key == "render_engine":
                s = str(val or "keep")
                if s in _VALID_ENGINES:
                    clean[key] = s
            elif key == "cycles_device":
                s = str(val or "keep")
                if s in _VALID_DEVICES:
                    clean[key] = s
            elif key == "adaptive_threshold":
                clean[key] = round(max(0.001, min(1.0, _strict_float(val))), 4)
            elif key == "samples":
                clean[key] = max(1, min(16384, _strict_int(val)))
            elif key == "denoiser":
                s = str(val or "AUTO")
                if s in _VALID_DENOISERS:
                    clean[key] = s
            elif key == "resolution_percentage":
                clean[key] = max(10, min(400, _strict_int(val)))
            elif key == "output_format":
                s = str(val or "keep")
                if s in _VALID_FORMATS:
                    clean[key] = s
            elif key == "after_finish":
                s = str(val or "none")
                if s in _VALID_AFTER_FINISH:
                    clean[key] = s
            elif key == "language":
                s = str(val or "auto")
                if s in _VALID_LANGUAGES:
                    clean[key] = s
            elif key == "device":
                s = str(val or "auto")
                if s in _VALID_WHISPER_DEVICES:
                    clean[key] = s
            elif key == "compute_type":
                s = str(val or "auto")
                if s in _VALID_COMPUTE_TYPES:
                    clean[key] = s
            elif key == "beam_size":
                clean[key] = max(1, min(10, _strict_int(val)))
            elif key == "diarization_speakers":
                clean[key] = max(0, min(6, _strict_int(val)))
            elif key == "diarization_sensitivity":
                clean[key] = max(0, min(100, _strict_int(val)))
            elif key == "auto_save_format":
                s = str(val or "txt")
                if s in _VALID_EXPORT_FORMATS:
                    clean[key] = s
            elif key == "dictation_hud_position":
                s = str(val or "bottom").strip().lower()
                if s in _VALID_HUD_POSITIONS:
                    clean[key] = s
            elif key == "tg_whisper_reply_mode":
                s = str(val or "text").strip().lower()
                if s in _VALID_TG_WHISPER_REPLY_MODES:
                    clean[key] = s
            elif key == "tg_whisper_during_render":
                s = str(val or "cpu").strip().lower()
                if s in _VALID_TG_WHISPER_DURING_RENDER:
                    clean[key] = s
            elif key == "tg_upscale_model":
                s = str(val or "auto").strip()
                if s in _VALID_TG_UPSCALE_MODELS:
                    clean[key] = s
            elif key == "tg_upscale_scale":
                s = str(val or "4x").strip().lower()
                if s in _VALID_TG_UPSCALE_SCALES:
                    clean[key] = s
            elif key == "tg_upscale_format":
                s = str(val or "PNG").strip().upper()
                if s == "JPG":
                    s = "JPEG"
                if s in _VALID_TG_UPSCALE_FORMATS:
                    clean[key] = s
            elif key == "tg_upscale_face_restore":
                s = str(val or "none").strip().lower()
                if s in _VALID_TG_UPSCALE_FACES:
                    clean[key] = s
            elif key == "tg_upscale_during_render":
                s = str(val or "ask").strip().lower()
                if s in _VALID_TG_UPSCALE_DURING_RENDER:
                    clean[key] = s
            elif key == "mic_device":
                if val is None or val == "":
                    clean[key] = None
                else:
                    clean[key] = _strict_int(val)
            elif key == "mic_device_name":
                clean[key] = str(val or "").strip()
            elif key == "converter_favorite_presets":
                if isinstance(val, list):
                    favs: list[str] = []
                    seen_f: set[str] = set()
                    for item in val:
                        pid = str(item or "").strip()[:64]
                        if pid and pid not in seen_f:
                            seen_f.add(pid)
                            favs.append(pid)
                        if len(favs) >= 64:
                            break
                    clean[key] = favs
            elif key == "model":
                s = str(val if val is not None else "").strip()
                if s:
                    clean[key] = s
            elif key == "word_replacements":
                if isinstance(val, list):
                    valid_rules = []
                    for rule in val:
                        if isinstance(rule, dict):
                            src = str(rule.get("find") or rule.get("from") or "").strip()
                            dst = str(rule.get("replace") if "replace" in rule else (rule.get("to") or ""))
                            if src:
                                valid_rules.append({"find": src, "replace": dst})
                    clean[key] = valid_rules
            elif key in (
                "blender_path",
                "output_base_dir",
                "telegram_bot_token",
                "telegram_chat_id",
                "telegram_projects_dir",
                "save_dir",
                "initial_prompt",
                "hotkey_combo",
                "dictation_hotkey",
            ):
                clean[key] = str(val if val is not None else "").strip()
        except (TypeError, ValueError):
            continue
    return clean


def sanitize_remote_scenes(
    existing_scenes: list[dict[str, Any]],
    incoming_scenes: list[Any],
) -> list[dict[str, Any]] | None:
    """Safely apply remote (Telegram) scene edits without allowing output_dir override."""
    if not isinstance(incoming_scenes, list) or not existing_scenes:
        return None
    by_name = {
        str(sc.get("name") or ""): dict(sc)
        for sc in existing_scenes
        if isinstance(sc, dict) and sc.get("name")
    }
    if not by_name:
        return None

    result: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in incoming_scenes:
        if not isinstance(raw, dict):
            continue
        name = str(raw.get("name") or "")
        if not name or name not in by_name or name in seen:
            continue
        seen.add(name)
        merged = dict(by_name[name])
        if "enabled" in raw:
            merged["enabled"] = _to_bool(raw["enabled"])
        if "frame_start" in raw and raw["frame_start"] is not None:
            try:
                merged["frame_start"] = max(-1_000_000, min(1_000_000, _strict_int(raw["frame_start"])))
            except (TypeError, ValueError):
                pass
        if "frame_end" in raw and raw["frame_end"] is not None:
            try:
                merged["frame_end"] = max(-1_000_000, min(1_000_000, _strict_int(raw["frame_end"])))
            except (TypeError, ValueError):
                pass
        if int(merged.get("frame_end", 1)) < int(merged.get("frame_start", 1)):
            merged["frame_end"] = merged["frame_start"]
        if "frame_step" in raw and raw["frame_step"] is not None:
            try:
                merged["frame_step"] = max(1, min(1000, _strict_int(raw["frame_step"])))
            except (TypeError, ValueError):
                pass
        result.append(merged)

    # Preserve any scenes omitted from incoming payload at the end
    for sc in existing_scenes:
        name = str(sc.get("name") or "")
        if name and name not in seen:
            result.append(dict(sc))
    return result


# ------------------------------------------------------------------
# Cached, project-scoped render preview lookup
# ------------------------------------------------------------------
_PREVIEW_CACHE_LOCK = threading.Lock()
_PREVIEW_CACHE: dict[str, tuple[float, Path | None]] = {}
_PREVIEW_TTL_SEC = 2.5


def invalidate_preview_cache() -> None:
    with _PREVIEW_CACHE_LOCK:
        _PREVIEW_CACHE.clear()


def _scan_dir_newest(directory: Path, *, max_depth: int = 1) -> tuple[float, Path] | None:
    best_mtime = -1.0
    best_path: Path | None = None
    stack: list[tuple[Path, int]] = [(directory, 0)]
    while stack:
        cur, depth = stack.pop()
        try:
            with os.scandir(cur) as it:
                for entry in it:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            if depth < max_depth:
                                stack.append((Path(entry.path), depth + 1))
                        elif entry.is_file(follow_symlinks=False):
                            ext = os.path.splitext(entry.name)[1].lower()
                            if ext not in ALL_RENDER_EXTS:
                                continue
                            st = entry.stat(follow_symlinks=False)
                            if st.st_size <= 0:
                                continue
                            if st.st_mtime > best_mtime:
                                best_mtime = st.st_mtime
                                best_path = Path(entry.path)
                    except OSError:
                        continue
        except OSError:
            continue
    return (best_mtime, best_path) if best_path is not None else None


def find_latest_render_file(
    status: dict[str, Any],
    active_project: dict[str, Any] | None,
    output_base_dir: str = "",
    preferred_dir: str = "",
    *,
    use_cache: bool = True,
) -> Path | None:
    """Locate the newest rendered frame/video belonging to the active project (or preferred_dir)."""
    active_blend = str((active_project or {}).get("path") or "").lower()
    st_blend = str(status.get("blend_path") or "").lower()
    status_matches_project = (not active_blend) or (st_blend == active_blend)

    # 1. Explicit preferred directory (e.g. just-finished scene)
    if preferred_dir:
        pdir = Path(preferred_dir)
        if pdir.is_dir():
            hit = _scan_dir_newest(pdir, max_depth=0)
            if hit is not None:
                return hit[1]

    # 2. Fast path: runner's last_saved_file if it belongs to current project
    if status_matches_project:
        last_saved = str(status.get("last_saved_file") or "").strip()
        if last_saved:
            p = Path(last_saved)
            try:
                if p.is_file() and p.stat().st_size > 0:
                    return p
            except OSError:
                pass

    cache_key = f"{active_blend}|{st_blend if status_matches_project else ''}|{output_base_dir}"
    now = time.monotonic()
    if use_cache:
        with _PREVIEW_CACHE_LOCK:
            cached = _PREVIEW_CACHE.get(cache_key)
            if cached and (now - cached[0]) < _PREVIEW_TTL_SEC:
                cpath = cached[1]
                if cpath is None or cpath.is_file():
                    return cpath

    candidate_dirs: list[Path] = []
    seen_dirs: set[str] = set()

    def _add_dir(raw: str) -> None:
        raw = str(raw or "").strip()
        if not raw:
            return
        key = raw.lower().rstrip("\\/")
        if key in seen_dirs:
            return
        d = Path(raw)
        if d.is_dir():
            seen_dirs.add(key)
            candidate_dirs.append(d)

    if status_matches_project:
        _add_dir(str(status.get("current_output_dir") or ""))

    if active_project:
        for sc in active_project.get("scenes") or []:
            _add_dir(str(sc.get("output_dir") or ""))

    best_mtime = -1.0
    best_path: Path | None = None
    for d in candidate_dirs:
        hit = _scan_dir_newest(d, max_depth=0)
        if hit and hit[0] > best_mtime:
            best_mtime, best_path = hit

    # Fallback: scan base output directory recursively up to depth 2 only when no project is open
    if best_path is None and not active_project and output_base_dir:
        base_d = Path(output_base_dir)
        if base_d.is_dir():
            hit = _scan_dir_newest(base_d, max_depth=2)
            if hit:
                best_path = hit[1]

    with _PREVIEW_CACHE_LOCK:
        if len(_PREVIEW_CACHE) > 16:
            _PREVIEW_CACHE.clear()
        _PREVIEW_CACHE[cache_key] = (now, best_path)

    return best_path


# ------------------------------------------------------------------
# Frame Sequence Audit (Task 1: Frame Checker)
# ------------------------------------------------------------------
def scan_scene_frames(
    output_dir: str,
    frame_start: int,
    frame_end: int,
    frame_step: int = 1,
    scene_name: str = "",
) -> dict[str, Any]:
    """Audit rendered image sequence in output_dir against expected frame range."""
    try:
        f_start = _strict_int(frame_start)
        f_end = max(f_start, _strict_int(frame_end))
        f_step = max(1, _strict_int(frame_step))
    except (TypeError, ValueError):
        return {"ok": False, "error": "Некорректные номера кадров"}
    total_expected = ((f_end - f_start) // f_step) + 1
    if total_expected > MAX_SEQUENCE_SLOTS:
        return {
            "ok": False,
            "error": (
                f"Слишком большой диапазон кадров ({f_start}..{f_end}, шаг {f_step}: "
                f"{total_expected} кадров, максимум {MAX_SEQUENCE_SLOTS})"
            ),
        }
    expected_frames = list(range(f_start, f_end + 1, f_step))
    expected_set = set(expected_frames)

    out_path = Path(str(output_dir or "").strip())
    if not str(output_dir or "").strip() or not out_path.is_dir():
        return {
            "ok": True,
            "exists": False,
            "output_dir": str(output_dir or ""),
            "scene_name": scene_name,
            "frame_start": f_start,
            "frame_end": f_end,
            "frame_step": f_step,
            "total_expected": total_expected,
            "found_count": 0,
            "valid_count": 0,
            "missing_count": total_expected,
            "missing_frames": expected_frames,
            "missing_ranges": format_frame_ranges(expected_frames, step=f_step),
            "corrupt_count": 0,
            "corrupt_frames": [],
            "corrupt_ranges": "",
            "corrupt_details": [],
            "median_size_bytes": 0,
            "median_size_label": "",
            "detected_format": "",
            "has_sequence": False,
            "status": "empty",
            "summary": "Папка вывода ещё не создана",
        }

    # Group matching sequence files by (prefix_lower, ext_lower)
    preferred_prefix = f"{sanitize_filename(scene_name)}_".lower() if scene_name else ""
    groups: dict[tuple[str, str], dict[int, dict[str, Any]]] = {}
    try:
        with os.scandir(out_path) as it:
            for entry in it:
                try:
                    if not entry.is_file(follow_symlinks=False):
                        continue
                    parsed = parse_sequence_filename(entry.name)
                    if parsed is None:
                        continue
                    prefix, frame_num, ext, _width = parsed
                    if ext not in SEQUENCE_EXTENSIONS:
                        continue
                    key = (prefix.lower(), ext)
                    bucket = groups.setdefault(key, {})
                    st = entry.stat(follow_symlinks=False)
                    # If same frame number appears twice in same group, keep the newer one
                    prev = bucket.get(frame_num)
                    if prev is None or st.st_mtime >= prev["mtime"]:
                        bucket[frame_num] = {
                            "frame": frame_num,
                            "filename": entry.name,
                            "path": str(Path(entry.path)),
                            "size_bytes": int(st.st_size),
                            "mtime": float(st.st_mtime),
                            "ext": ext,
                        }
                except OSError:
                    continue
    except OSError as exc:
        return {"ok": False, "error": f"Не удалось просканировать папку: {exc}"}

    if not groups:
        return {
            "ok": True,
            "exists": True,
            "output_dir": str(out_path),
            "scene_name": scene_name,
            "frame_start": f_start,
            "frame_end": f_end,
            "frame_step": f_step,
            "total_expected": total_expected,
            "found_count": 0,
            "valid_count": 0,
            "missing_count": total_expected,
            "missing_frames": expected_frames,
            "missing_ranges": format_frame_ranges(expected_frames, step=f_step),
            "corrupt_count": 0,
            "corrupt_frames": [],
            "corrupt_ranges": "",
            "corrupt_details": [],
            "median_size_bytes": 0,
            "median_size_label": "",
            "detected_format": "",
            "has_sequence": False,
            "status": "empty",
            "summary": "В папке нет файлов секвенции (PNG, JPG, EXR, TIFF, WebP)",
        }

    # Select best sequence group: prioritize matching scene prefix inside expected range
    scene_stem_low = sanitize_filename(scene_name).lower() if scene_name else ""

    def _group_score(item: tuple[tuple[str, str], dict[int, dict[str, Any]]]) -> tuple[int, int, int, int]:
        (pref_low, _ext), fmap = item
        in_range = sum(1 for f in fmap if f in expected_set)
        if preferred_prefix and pref_low == preferred_prefix:
            pref_bonus = 2
        elif scene_stem_low and pref_low.rstrip("_- .") == scene_stem_low:
            pref_bonus = 1
        else:
            pref_bonus = 0
        return (pref_bonus if in_range > 0 else 0, in_range, pref_bonus, len(fmap))

    chosen_key, chosen_map = max(groups.items(), key=_group_score)
    detected_fmt = chosen_key[1].lstrip(".").upper()

    found_expected: list[dict[str, Any]] = []
    missing_frames: list[int] = []
    for f in expected_frames:
        hit = chosen_map.get(f)
        if hit is not None:
            found_expected.append(hit)
        else:
            missing_frames.append(f)

    # Detect corrupt/empty frames: 0 bytes always; < 15% of median size when >= 3 non-zero frames exist
    non_zero_sizes = [item["size_bytes"] for item in found_expected if item["size_bytes"] > 0]
    med_size = int(median(non_zero_sizes)) if non_zero_sizes else 0
    small_threshold = med_size * 0.15 if (len(non_zero_sizes) >= 3 and med_size > 0) else 0.0

    corrupt_details: list[dict[str, Any]] = []
    for item in found_expected:
        sz = item["size_bytes"]
        if sz <= 0:
            corrupt_details.append(
                {
                    "frame": item["frame"],
                    "filename": item["filename"],
                    "size_bytes": sz,
                    "size_label": format_file_size(sz),
                    "reason": "empty",
                }
            )
        elif small_threshold > 0 and sz < small_threshold:
            corrupt_details.append(
                {
                    "frame": item["frame"],
                    "filename": item["filename"],
                    "size_bytes": sz,
                    "size_label": format_file_size(sz),
                    "reason": "small",
                }
            )

    corrupt_frames = [d["frame"] for d in corrupt_details]
    found_count = len(found_expected)
    valid_count = max(0, found_count - len(corrupt_frames))
    missing_count = len(missing_frames)
    corrupt_count = len(corrupt_frames)

    if found_count == 0:
        status = "empty"
        summary = f"Не найдено ни одного кадра из {total_expected} ({detected_fmt})"
    elif missing_count == 0 and corrupt_count == 0:
        status = "ok"
        summary = f"Все {total_expected} кадров на месте ({detected_fmt})"
    else:
        status = "issues"
        parts = [f"Найдено {found_count} из {total_expected} ({detected_fmt})"]
        if missing_count:
            parts.append(f"пропущено: {missing_count}")
        if corrupt_count:
            parts.append(f"подозрительных: {corrupt_count}")
        summary = ", ".join(parts)

    return {
        "ok": True,
        "exists": True,
        "output_dir": str(out_path),
        "scene_name": scene_name,
        "frame_start": f_start,
        "frame_end": f_end,
        "frame_step": f_step,
        "total_expected": total_expected,
        "found_count": found_count,
        "valid_count": valid_count,
        "missing_count": missing_count,
        "missing_frames": missing_frames,
        "missing_ranges": format_frame_ranges(missing_frames, step=f_step),
        "corrupt_count": corrupt_count,
        "corrupt_frames": corrupt_frames,
        "corrupt_ranges": format_frame_ranges(corrupt_frames, step=f_step),
        "corrupt_details": corrupt_details,
        "median_size_bytes": med_size,
        "median_size_label": format_file_size(med_size) if med_size > 0 else "",
        "detected_format": detected_fmt,
        "has_sequence": len(chosen_map) > 0,
        "status": status,
        "summary": summary,
    }
