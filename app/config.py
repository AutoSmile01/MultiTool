from __future__ import annotations

import copy
import ctypes
import json
import os
import re
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
THEMES_DIR = BASE_DIR / "themes"
FONTS_DIR = BASE_DIR / "fonts"
DEFAULT_OUTPUT_DIR = BASE_DIR / "renders"
DEFAULT_TRANSCRIPTS_DIR = BASE_DIR / "transcripts"
RECORDINGS_DIR = DATA_DIR / "recordings"
MODELS_DIR = DATA_DIR / "models"
UPSCALE_MODELS_DIR = MODELS_DIR / "upscale"
UPSCALE_PREVIEW_DIR = DATA_DIR / "upscale_preview"

SETTINGS_FILE = DATA_DIR / "settings.json"
PROJECTS_FILE = DATA_DIR / "projects.json"
HISTORY_FILE = DATA_DIR / "history.json"
BLENDER_CACHE_FILE = DATA_DIR / "blender_cache.json"
STATS_FILE = DATA_DIR / "stats.json"

DEFAULT_TOOL_ORDER: tuple[str, ...] = (
    "render",
    "transcriber",
    "viewer",
    "converter",
    "upscaler",
)

DEFAULT_SETTINGS: dict[str, Any] = {
    # Navigation & Appearance (shared)
    "active_tool": "render",  # render | transcriber | viewer | converter | upscaler
    "tab_order": list(DEFAULT_TOOL_ORDER),
    "theme": "deep-slate",
    "accent_color": None,
    "accent_shade": 500,
    "ui_scale": 100,
    "transcript_font_size": 15,
    "transcript_line_height": 1.6,
    "ui_font": "system",
    "transcript_font": "system",
    "sidebar_width": 272,
    "sidebar_collapsed": False,
    "settings_nav_width": 204,
    "conv_split_ratio": 0.57,
    "render_log_height": 210,
    "up_preview_height": 340,
    "up_models_height": 250,
    # RenderQueue (Blender)
    "blender_path": "",
    "blender_path_custom": False,
    "output_base_dir": str(DEFAULT_OUTPUT_DIR),
    "output_base_dir_custom": False,
    "auto_subfolder_per_scene": True,
    "override_render_settings": True,
    "render_engine": "keep",  # keep | CYCLES | EEVEE
    "cycles_device": "keep",  # keep | GPU | CPU
    "use_adaptive_sampling": True,
    "adaptive_threshold": 0.05,
    "samples": 128,
    "use_denoising": True,
    "denoiser": "AUTO",  # AUTO | OPENIMAGEDENOISE | OPTIX
    "resolution_percentage": 100,
    "output_format": "keep",  # keep | PNG | JPEG | OPEN_EXR | FFMPEG_MP4
    "after_finish": "sound",  # none | sound | open_folder | sleep | shutdown
    "telegram_enabled": False,
    "telegram_bot_token": "",
    "telegram_chat_id": "",
    "telegram_notify_each_scene": False,
    "telegram_notify_on_error": True,
    "telegram_remote_enabled": True,
    "telegram_notify_on_startup": False,
    "telegram_send_preview_on_scene": False,
    "telegram_projects_dir": "",
    # System & Tray
    "autostart_windows": False,
    "start_minimized_to_tray": False,
    "close_to_tray": False,
    # Voice Transcriber
    "save_dir": str(DEFAULT_TRANSCRIPTS_DIR),
    "save_dir_custom": False,
    "auto_save": False,
    "auto_save_format": "txt",  # txt | md | srt
    "save_timestamps": False,
    "model": "large-v3-turbo",
    "language": "auto",  # auto | ru | en
    "device": "auto",  # auto | cuda | cpu
    "compute_type": "auto",  # auto | float16 | int8
    "beam_size": 5,
    "initial_prompt": "",
    "vad_filter": True,
    "diarization_enabled": True,
    "diarization_speakers": 0,  # 0 = auto, 1 = monologue, 2..6 = fixed count
    "diarization_sensitivity": 50,
    "realtime_enabled": True,
    "mic_device": None,
    "mic_device_name": "",
    "replacements_enabled": True,
    "word_replacements": [],
    "hotkey_enabled": False,
    "hotkey_combo": "ctrl+alt+r",
    "hotkey_auto_copy": True,
    "show_timestamps": False,
    # Dictation (Push-to-Type)
    "dictation_enabled": False,
    "dictation_hotkey": "ctrl+alt+space",
    "dictation_sound_feedback": True,
    "dictation_restore_clipboard": True,
    "dictation_trailing_space": False,
    "dictation_save_to_history": False,
    "dictation_hud_position": "bottom",  # bottom | top | hidden
    # Telegram Pocket Whisper
    "tg_whisper_enabled": True,
    "tg_whisper_diarize": False,
    "tg_whisper_save_history": True,
    "tg_whisper_reply_mode": "text",  # text | text_and_txt | srt
    "tg_whisper_during_render": "cpu",  # ask | cpu | defer
    # Telegram Image Upscale
    "tg_upscale_enabled": True,
    "tg_upscale_model": "auto",  # auto | kandinsky_sr2_w4a8 | 4x_ultrasharp | realesrgan_x4_anime
    "tg_upscale_scale": "4x",  # 2x | 4x
    "tg_upscale_format": "PNG",  # PNG | JPEG | WEBP
    "tg_upscale_face_restore": "none",  # none | codeformer | gfpgan_v14
    "tg_upscale_during_render": "ask",  # ask | cpu | defer
    # Converter
    "converter_favorite_presets": ["webp85", "mp4_h264", "aud_mp3_320"],
}

MAX_HISTORY_ITEMS = 300
_SIDECAR_SEGMENTS_THRESHOLD = 200


def ensure_directories() -> None:
    for d in (
        DATA_DIR,
        THEMES_DIR,
        FONTS_DIR,
        DEFAULT_OUTPUT_DIR,
        DEFAULT_TRANSCRIPTS_DIR,
        RECORDINGS_DIR,
        MODELS_DIR,
        UPSCALE_MODELS_DIR,
        UPSCALE_PREVIEW_DIR,
    ):
        d.mkdir(parents=True, exist_ok=True)


_JSON_WRITE_LOCK = threading.Lock()


def write_text_atomic(path: Path, content: str, *, do_fsync: bool = True) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with _JSON_WRITE_LOCK:
        tmp_path = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        try:
            with tmp_path.open("w", encoding="utf-8", newline="\n") as fh:
                fh.write(content)
                fh.flush()
                if do_fsync:
                    try:
                        os.fsync(fh.fileno())
                    except OSError:
                        pass
            for attempt in range(4):
                try:
                    os.replace(tmp_path, path)
                    return
                except PermissionError:
                    if attempt == 3:
                        raise
                    time.sleep(0.05 * (attempt + 1))
        finally:
            if tmp_path.exists():
                try:
                    tmp_path.unlink(missing_ok=True)
                except Exception:
                    pass


def write_json_atomic(
    path: Path,
    payload: Any,
    *,
    compact: bool = False,
    do_fsync: bool = True,
) -> None:
    if compact:
        content = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    else:
        content = json.dumps(payload, ensure_ascii=False, indent=2)
    write_text_atomic(path, content, do_fsync=do_fsync)


def _write_json_atomic(path: Path, payload: Any) -> None:
    write_json_atomic(path, payload)


def _iter_local_drive_roots() -> list[Path]:
    """Return existing local Windows drive roots without probing offline network drives."""
    if os.name != "nt":
        return [Path("/")]
    roots: list[Path] = []
    try:
        bitmask = ctypes.windll.kernel32.GetLogicalDrives()
        get_drive_type = ctypes.windll.kernel32.GetDriveTypeW
        # 2 = DRIVE_REMOVABLE, 3 = DRIVE_FIXED
        for i in range(26):
            if not (bitmask & (1 << i)):
                continue
            letter = chr(ord("A") + i)
            root_str = f"{letter}:\\"
            try:
                dtype = get_drive_type(root_str)
            except Exception:
                dtype = 3
            if dtype in (2, 3):
                roots.append(Path(root_str))
        if roots:
            return roots
    except Exception:
        pass
    for letter in "CDEFGHIJKLMNOPQRSTUVWXYZ":
        drive = Path(f"{letter}:\\")
        if drive.exists():
            roots.append(drive)
    return roots


# ------------------------------------------------------------------
# Blender Installation Discovery
# ------------------------------------------------------------------
def _parse_version_tuple(version_str: str) -> tuple[int, ...]:
    nums = re.findall(r"\d+", version_str or "")
    return tuple(int(n) for n in nums[:3]) if nums else (0, 0, 0)


def _guess_version_from_layout(exe: Path) -> str:
    """Fast fallback: inspect version subfolders like '5.3' inside Blender's directory."""
    parent = exe.parent
    candidates: list[tuple[tuple[int, ...], str]] = []
    try:
        for child in parent.iterdir():
            if child.is_dir() and re.fullmatch(r"\d+\.\d+(?:\.\d+)?", child.name):
                candidates.append((_parse_version_tuple(child.name), child.name))
    except Exception:
        pass
    if candidates:
        candidates.sort(key=lambda item: item[0], reverse=True)
        return candidates[0][1]
    m = re.search(r"(\d+\.\d+(?:\.\d+)?)", parent.name)
    return m.group(1) if m else ""


def _load_blender_version_cache() -> dict[str, dict[str, Any]]:
    if not BLENDER_CACHE_FILE.is_file():
        return {}
    try:
        with _JSON_WRITE_LOCK:
            data = json.loads(BLENDER_CACHE_FILE.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except Exception:
        pass
    return {}


def _save_blender_version_cache(cache: dict[str, dict[str, Any]]) -> None:
    try:
        write_json_atomic(BLENDER_CACHE_FILE, cache)
    except Exception:
        pass


def _probe_blender_version(
    exe: Path,
    *,
    cache: dict[str, dict[str, Any]] | None = None,
    dirty_flag: list[bool] | None = None,
) -> str:
    try:
        st = exe.stat()
        key = str(exe.resolve()).lower()
        sig_mtime = int(st.st_mtime_ns)
        sig_size = int(st.st_size)
    except OSError:
        key = ""
        sig_mtime = 0
        sig_size = 0

    if cache is not None and key:
        entry = cache.get(key)
        if (
            isinstance(entry, dict)
            and entry.get("mtime_ns") == sig_mtime
            and entry.get("size") == sig_size
            and isinstance(entry.get("version"), str)
        ):
            return entry["version"]

    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if os.name == "nt" else 0
    ver = ""
    try:
        proc = subprocess.run(
            [str(exe), "--version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=8,
            creationflags=flags,
        )
        m = re.search(r"Blender\s+(\d+\.\d+(?:\.\d+)?)", proc.stdout or "")
        if m:
            ver = m.group(1)
    except Exception:
        pass
    if not ver:
        ver = _guess_version_from_layout(exe)

    if cache is not None and key:
        cache[key] = {"mtime_ns": sig_mtime, "size": sig_size, "version": ver}
        if dirty_flag is not None:
            dirty_flag[0] = True
    return ver


def _discover_steam_libraries() -> list[Path]:
    steam_roots: list[Path] = []
    seen: set[str] = set()

    def _add_root(p: Path) -> None:
        key = str(p).lower().rstrip("\\/")
        if key and key not in seen and p.exists():
            seen.add(key)
            steam_roots.append(p)

    if os.name == "nt":
        try:
            import winreg

            reg_locations = [
                (winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam", "SteamPath"),
                (winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam", "SteamExe"),
                (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam", "InstallPath"),
                (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Valve\Steam", "InstallPath"),
            ]
            for hive, subkey, value_name in reg_locations:
                try:
                    with winreg.OpenKey(hive, subkey) as k:
                        val, _ = winreg.QueryValueEx(k, value_name)
                        if val:
                            p = Path(str(val))
                            _add_root(p.parent if p.suffix.lower() == ".exe" else p)
                except Exception:
                    pass
        except Exception:
            pass

    for drive in _iter_local_drive_roots():
        for rel in (
            "Steam",
            "SteamLibrary",
            r"Program Files (x86)\Steam",
            r"Program Files\Steam",
            r"Games\Steam",
            r"Games\SteamLibrary",
        ):
            _add_root(drive / rel)

    extra: list[Path] = []
    for root in list(steam_roots):
        for vdf_rel in (r"steamapps\libraryfolders.vdf", r"config\libraryfolders.vdf"):
            vdf = root / vdf_rel
            if not vdf.is_file():
                continue
            try:
                text = vdf.read_text(encoding="utf-8", errors="replace")
                for m in re.finditer(r'"path"\s+"([^"]+)"', text):
                    lib_path = Path(m.group(1).replace("\\\\", "\\"))
                    if lib_path.exists():
                        extra.append(lib_path)
            except Exception:
                pass

    for p in extra:
        _add_root(p)

    return steam_roots


def detect_blender_installations() -> list[dict[str, str]]:
    found: list[dict[str, Any]] = []
    seen: set[str] = set()
    ver_cache = _load_blender_version_cache()
    cache_dirty = [False]

    def _add(exe: Path, source: str = "") -> None:
        if not exe.is_file():
            return
        try:
            resolved = str(exe.resolve())
        except Exception:
            resolved = str(exe)
        key = resolved.lower()
        if key in seen:
            return
        seen.add(key)

        ver = _probe_blender_version(exe, cache=ver_cache, dirty_flag=cache_dirty)
        is_steam = source == "Steam" or "steamapps" in key
        if ver:
            label = f"Blender {ver} (Steam)" if is_steam else f"Blender {ver}"
        elif is_steam:
            label = "Blender (Steam)"
        else:
            label = exe.parent.name or "Blender"

        found.append(
            {
                "path": resolved,
                "label": label,
                "version": ver,
                "_sort": (_parse_version_tuple(ver), 1 if is_steam else 0),
            }
        )

    for lib in _discover_steam_libraries():
        _add(lib / "steamapps" / "common" / "Blender" / "blender.exe", source="Steam")

    for drive in _iter_local_drive_roots():
        bf_root = drive / "Program Files" / "Blender Foundation"
        if not bf_root.exists():
            continue
        _add(bf_root / "blender.exe")
        try:
            for sub in bf_root.iterdir():
                if sub.is_dir():
                    _add(sub / "blender.exe")
        except Exception:
            pass

    for entry in os.environ.get("PATH", "").split(os.pathsep):
        cleaned = entry.strip().strip('"')
        if cleaned:
            _add(Path(cleaned) / "blender.exe")

    if cache_dirty[0]:
        _save_blender_version_cache(ver_cache)

    found.sort(key=lambda item: item["_sort"], reverse=True)
    return [
        {"path": item["path"], "label": item["label"], "version": item["version"]}
        for item in found
    ]


# ------------------------------------------------------------------
# Settings, Projects & History
# ------------------------------------------------------------------
def load_settings(*, detect_blender: bool = True) -> dict[str, Any]:
    ensure_directories()
    settings = copy.deepcopy(DEFAULT_SETTINGS)
    stored: dict[str, Any] = {}
    migrated = False
    if SETTINGS_FILE.exists():
        try:
            with _JSON_WRITE_LOCK:
                loaded = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                stored = loaded
                try:
                    from .render_domain import sanitize_settings_patch

                    clean_loaded = sanitize_settings_patch(stored)
                except Exception:
                    clean_loaded = stored
                settings.update(clean_loaded)
                if any(k in DEFAULT_SETTINGS and k not in clean_loaded for k in stored):
                    migrated = True
        except json.JSONDecodeError:
            try:
                stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
                backup = SETTINGS_FILE.with_name(f"settings.corrupt.{stamp}.json.bak")
                if not backup.exists():
                    with _JSON_WRITE_LOCK:
                        backup.write_bytes(SETTINGS_FILE.read_bytes())
            except Exception:
                pass
        except Exception:
            pass

    # Auto-detect newest blender_path unless custom (never downgrade an existing valid path)
    raw_blender = str(settings.get("blender_path") or "").strip()
    is_custom_blender = bool(stored.get("blender_path_custom"))
    raw_exists = bool(raw_blender and Path(raw_blender).is_file())
    if detect_blender and (not is_custom_blender or not raw_exists):
        installs = detect_blender_installations()
        if installs:
            best = installs[0]
            should_replace = not raw_exists
            if raw_exists and best["path"].lower() != raw_blender.lower():
                cur_match = next(
                    (i for i in installs if i["path"].lower() == raw_blender.lower()),
                    None,
                )
                cur_ver = _parse_version_tuple(cur_match["version"] if cur_match else "")
                best_ver = _parse_version_tuple(best["version"])
                if best_ver > cur_ver and cur_ver != (0, 0, 0):
                    should_replace = True
                elif best_ver > (0, 0, 0) and not cur_match:
                    should_replace = True
            if should_replace and best["path"] != raw_blender:
                settings["blender_path"] = best["path"]
                settings["blender_path_custom"] = False
                migrated = True

    # Keep output_base_dir pointing to MultiTool/renders unless custom.
    # If a custom drive is temporarily disconnected, keep the saved setting intact.
    raw_out = str(settings.get("output_base_dir") or "").strip()
    is_custom_out = bool(stored.get("output_base_dir_custom"))
    if not raw_out or not is_custom_out:
        if raw_out != str(DEFAULT_OUTPUT_DIR):
            migrated = True
        settings["output_base_dir"] = str(DEFAULT_OUTPUT_DIR)
        settings["output_base_dir_custom"] = False
    else:
        try:
            out_p = Path(raw_out)
            if out_p.drive and not Path(f"{out_p.drive}\\").exists():
                pass
            else:
                out_p.mkdir(parents=True, exist_ok=True)
        except Exception:
            pass

    # Keep save_dir pointing to MultiTool/transcripts unless custom.
    raw_save_dir = str(settings.get("save_dir") or "").strip()
    is_custom_save = bool(stored.get("save_dir_custom"))
    if not raw_save_dir or not is_custom_save:
        if raw_save_dir != str(DEFAULT_TRANSCRIPTS_DIR):
            migrated = True
        settings["save_dir"] = str(DEFAULT_TRANSCRIPTS_DIR)
        settings["save_dir_custom"] = False
    else:
        try:
            save_p = Path(raw_save_dir)
            if save_p.drive and not Path(f"{save_p.drive}\\").exists():
                pass
            else:
                save_p.mkdir(parents=True, exist_ok=True)
        except Exception:
            pass

    if settings.get("active_tool") not in ("render", "transcriber", "viewer", "converter", "upscaler"):
        settings["active_tool"] = "render"

    if migrated and SETTINGS_FILE.exists():
        try:
            _write_json_atomic(SETTINGS_FILE, settings)
        except Exception:
            pass
    return settings


def resolve_effective_dir(configured_path: str | None, fallback: Path) -> Path:
    raw = str(configured_path or "").strip()
    if raw:
        candidate = Path(raw)
        try:
            if not candidate.drive or Path(f"{candidate.drive}\\").exists():
                candidate.mkdir(parents=True, exist_ok=True)
                return candidate
        except Exception:
            pass
    fallback.mkdir(parents=True, exist_ok=True)
    return fallback


def save_settings(settings: dict[str, Any]) -> dict[str, Any]:
    ensure_directories()
    merged = copy.deepcopy(DEFAULT_SETTINGS)
    merged.update(settings)
    _write_json_atomic(SETTINGS_FILE, merged)
    return merged


def _load_json_list_safe(path: Path) -> list[dict[str, Any]]:
    ensure_directories()
    if not path.exists():
        return []
    with _JSON_WRITE_LOCK:
        for attempt in range(3):
            try:
                raw = path.read_text(encoding="utf-8")
                data = json.loads(raw)
                return data if isinstance(data, list) else []
            except PermissionError:
                if attempt < 2:
                    time.sleep(0.08 * (attempt + 1))
                    continue
                return []
            except json.JSONDecodeError:
                try:
                    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
                    backup = path.with_name(f"{path.stem}.corrupt.{stamp}{path.suffix}.bak")
                    if not backup.exists():
                        backup.write_bytes(path.read_bytes())
                except Exception:
                    pass
                return []
            except Exception:
                return []
    return []


def load_projects() -> list[dict[str, Any]]:
    return _load_json_list_safe(PROJECTS_FILE)


def save_projects(items: list[dict[str, Any]]) -> None:
    ensure_directories()
    _write_json_atomic(PROJECTS_FILE, items)


def get_history_items_dir() -> Path:
    return HISTORY_FILE.parent / "history"


def _safe_history_item_id(item_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9_-]", "", str(item_id or ""))[:80]


def save_history_item_segments(item_id: str, segments: list[dict[str, Any]]) -> None:
    safe_id = _safe_history_item_id(item_id)
    if not safe_id:
        return
    seg_path = get_history_items_dir() / f"{safe_id}.json"
    write_json_atomic(seg_path, segments, compact=True, do_fsync=True)


def load_history_item_segments(item_id: str) -> list[dict[str, Any]] | None:
    safe_id = _safe_history_item_id(item_id)
    if not safe_id:
        return None
    seg_path = get_history_items_dir() / f"{safe_id}.json"
    if not seg_path.is_file():
        return None
    try:
        with _JSON_WRITE_LOCK:
            data = json.loads(seg_path.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else None
    except Exception:
        return None


def delete_history_item_segments(item_id: str) -> None:
    safe_id = _safe_history_item_id(item_id)
    if not safe_id:
        return
    seg_path = get_history_items_dir() / f"{safe_id}.json"
    try:
        if seg_path.exists():
            seg_path.unlink(missing_ok=True)
    except OSError:
        pass


def load_history() -> list[dict[str, Any]]:
    items = _load_json_list_safe(HISTORY_FILE)
    for item in items:
        if isinstance(item, dict) and item.get("segments_external") and "segments" not in item:
            loaded_segs = load_history_item_segments(str(item.get("id") or ""))
            if loaded_segs is not None:
                item["segments"] = loaded_segs
    return items


def save_history(
    items: list[dict[str, Any]],
    *,
    fast_autosave: bool = False,
) -> None:
    ensure_directories()
    if len(items) > MAX_HISTORY_ITEMS:
        for evicted in items[MAX_HISTORY_ITEMS:]:
            if isinstance(evicted, dict) and evicted.get("id"):
                delete_history_item_segments(str(evicted["id"]))
        del items[MAX_HISTORY_ITEMS:]

    index_items: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        segs = item.get("segments")
        item_id = str(item.get("id") or "")
        if isinstance(segs, list) and len(segs) > _SIDECAR_SEGMENTS_THRESHOLD and item_id:
            if not fast_autosave:
                save_history_item_segments(item_id, segs)
            slim = {k: v for k, v in item.items() if k != "segments"}
            slim["segments_external"] = True
            slim["has_segments"] = True
            index_items.append(slim)
        else:
            if item.get("segments_external") and isinstance(segs, list):
                if item_id:
                    delete_history_item_segments(item_id)
                item.pop("segments_external", None)
                clean_item = {k: v for k, v in item.items() if k != "segments_external"}
                index_items.append(clean_item)
            else:
                index_items.append(item)

    write_json_atomic(
        HISTORY_FILE,
        index_items,
        compact=fast_autosave,
        do_fsync=not fast_autosave,
    )


# ------------------------------------------------------------------
# Transcript Formatting & Export Helpers
# ------------------------------------------------------------------
def format_timestamp_srt(seconds: float) -> str:
    ms_total = max(0, int(round(seconds * 1000)))
    hours, rem = divmod(ms_total, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    secs, ms = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{ms:03d}"


def format_timestamp_short(seconds: float) -> str:
    total = max(0, int(seconds))
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours:02d}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


_DEFAULT_SPEAKER_RE = re.compile(r"^Человек \d+$")


def has_custom_speaker_names(speakers: dict[str, str] | None) -> bool:
    if not speakers:
        return False
    return any(not _DEFAULT_SPEAKER_RE.match(str(v).strip()) for v in speakers.values())


def format_transcript_with_speakers(
    segments: list[dict[str, Any]],
    speakers: dict[str, str] | None = None,
    *,
    force_labels: bool = False,
) -> str:
    if not segments:
        return ""
    speakers = speakers or {}
    seg_spk_ids = [s.get("speaker") for s in segments if s.get("speaker")]
    unique_spks = list(dict.fromkeys(seg_spk_ids))

    use_labels = bool(speakers) and (
        force_labels or len(unique_spks) >= 2 or has_custom_speaker_names(speakers)
    )
    if not use_labels:
        return " ".join(
            (s.get("text") or "").strip() for s in segments if (s.get("text") or "").strip()
        ).strip()

    turns: list[tuple[str, list[str]]] = []
    for seg in segments:
        seg_text = (seg.get("text") or "").strip()
        if not seg_text:
            continue
        spk_id = str(seg.get("speaker") or "speaker_1")
        spk_name = str(speakers.get(spk_id) or spk_id)
        if turns and turns[-1][0] == spk_name:
            turns[-1][1].append(seg_text)
        else:
            turns.append((spk_name, [seg_text]))

    return "\n\n".join(f"{name}: {' '.join(parts)}" for name, parts in turns).strip()


def build_export_content(
    item: dict[str, Any], fmt: str, *, include_timestamps: bool = False
) -> str:
    fmt = fmt.lower().lstrip(".")
    text = (item.get("text") or "").strip()
    segments = item.get("segments") or []
    speakers = item.get("speakers") or {}
    seg_spks = list(
        dict.fromkeys(s.get("speaker") for s in segments if isinstance(s, dict) and s.get("speaker"))
    )
    show_spk = bool(speakers) and (
        len(seg_spks) >= 2 or len(speakers) >= 2 or has_custom_speaker_names(speakers)
    )

    def _parse_seg_times(seg: dict[str, Any]) -> tuple[float, float]:
        raw_start = seg.get("start")
        raw_end = seg.get("end")
        try:
            s_val = max(0.0, float(raw_start)) if raw_start is not None else 0.0
        except (TypeError, ValueError):
            s_val = 0.0
        try:
            e_val = float(raw_end) if raw_end is not None else (s_val + 0.5)
        except (TypeError, ValueError):
            e_val = s_val + 0.5
        if e_val <= s_val:
            e_val = s_val + 0.1
        return s_val, e_val

    if fmt == "srt":
        if not segments:
            if not text:
                return ""
            dur = float(item.get("duration") or 0.0)
            end_ts = format_timestamp_srt(dur if dur > 0.2 else 5.0)
            return f"1\n00:00:00,000 --> {end_ts}\n{text}\n"
        lines: list[str] = []
        block_idx = 0
        for seg in segments:
            if not isinstance(seg, dict):
                continue
            seg_text = (seg.get("text") or "").strip()
            if not seg_text:
                continue
            s_val, e_val = _parse_seg_times(seg)
            start = format_timestamp_srt(s_val)
            end = format_timestamp_srt(e_val)
            spk_id = seg.get("speaker")
            if show_spk and spk_id and spk_id in speakers:
                seg_text = f"{speakers[spk_id]}: {seg_text}"
            block_idx += 1
            lines.append(f"{block_idx}\n{start} --> {end}\n{seg_text}\n")
        return "\n".join(lines)

    if fmt == "md":
        title = item.get("title") or "Расшифровка"
        created = item.get("created_at") or datetime.now().strftime("%Y-%m-%d %H:%M")
        lang = item.get("language") or ""
        model = item.get("model") or ""
        meta = f"> Дата: {created}"
        if lang:
            meta += f" | Язык: {lang}"
        if model:
            meta += f" | Модель: {model}"
        if speakers:
            meta += f" | Собеседники: {', '.join(speakers.values())}"
        parts = [f"# {title}", "", meta, "", text]
        if segments:
            parts.extend(["", "## Таймкоды", ""])
            for seg in segments:
                if not isinstance(seg, dict):
                    continue
                s_val, e_val = _parse_seg_times(seg)
                ts_start = format_timestamp_short(s_val)
                ts_end = format_timestamp_short(e_val)
                spk_id = seg.get("speaker")
                spk_prefix = (
                    f"**{speakers[spk_id]}:** "
                    if (show_spk and spk_id and spk_id in speakers)
                    else ""
                )
                parts.append(
                    f"- **[{ts_start} - {ts_end}]** {spk_prefix}{(seg.get('text') or '').strip()}"
                )
        return "\n".join(parts) + "\n"

    if include_timestamps and segments:
        ts_lines: list[str] = []
        for seg in segments:
            if not isinstance(seg, dict):
                continue
            seg_text = (seg.get("text") or "").strip()
            if not seg_text:
                continue
            s_val, e_val = _parse_seg_times(seg)
            ts_start = format_timestamp_short(s_val)
            ts_end = format_timestamp_short(e_val)
            spk_id = seg.get("speaker")
            if show_spk and spk_id and spk_id in speakers:
                ts_lines.append(f"[{ts_start} - {ts_end}] {speakers[spk_id]}: {seg_text}")
            else:
                ts_lines.append(f"[{ts_start} - {ts_end}] {seg_text}")
        if ts_lines:
            return "\n".join(ts_lines) + "\n"

    return text + "\n"


_WIN_RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def sanitize_filename(name: str) -> str:
    invalid = '<>:"/\\|?*'
    cleaned = "".join(
        "_" if (ch in invalid or ord(ch) < 32) else ch for ch in str(name or "")
    )
    cleaned = cleaned[:100].strip(" .") or "item"
    stem = cleaned.split(".")[0].upper()
    if stem in _WIN_RESERVED_NAMES:
        cleaned = f"_{cleaned}"
    return cleaned
