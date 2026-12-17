from __future__ import annotations

import json
import os
import re
import subprocess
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

SETTINGS_FILE = DATA_DIR / "settings.json"
PROJECTS_FILE = DATA_DIR / "projects.json"
HISTORY_FILE = DATA_DIR / "history.json"

DEFAULT_SETTINGS: dict[str, Any] = {
    # Navigation & Appearance (shared)
    "active_tool": "render",  # render | transcriber
    "theme": "deep-slate",
    "accent_color": None,
    "accent_shade": 500,
    "ui_scale": 100,
    "transcript_font_size": 15,
    "transcript_line_height": 1.6,
    "ui_font": "system",
    "transcript_font": "system",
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
    "after_finish": "sound",  # none | sound | open_folder
    "telegram_enabled": False,
    "telegram_bot_token": "",
    "telegram_chat_id": "",
    "telegram_notify_each_scene": False,
    "telegram_notify_on_error": True,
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
    "replacements_enabled": True,
    "word_replacements": [],
    "hotkey_enabled": False,
    "hotkey_combo": "ctrl+alt+r",
    "hotkey_auto_copy": True,
    "show_timestamps": False,
}


def ensure_directories() -> None:
    for d in (
        DATA_DIR,
        THEMES_DIR,
        FONTS_DIR,
        DEFAULT_OUTPUT_DIR,
        DEFAULT_TRANSCRIPTS_DIR,
        RECORDINGS_DIR,
    ):
        d.mkdir(parents=True, exist_ok=True)


def _write_json_atomic(path: Path, payload: Any) -> None:
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    tmp_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    os.replace(tmp_path, path)


# ------------------------------------------------------------------
# Blender Installation Discovery
# ------------------------------------------------------------------
def _parse_version_tuple(version_str: str) -> tuple[int, ...]:
    nums = re.findall(r"\d+", version_str or "")
    return tuple(int(n) for n in nums[:3]) if nums else (0, 0, 0)


def _probe_blender_version(exe: Path) -> str:
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if os.name == "nt" else 0
    try:
        proc = subprocess.run(
            [str(exe), "--version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=4,
            creationflags=flags,
        )
        m = re.search(r"Blender\s+(\d+\.\d+(?:\.\d+)?)", proc.stdout or "")
        if m:
            return m.group(1)
    except Exception:
        pass
    m = re.search(r"(\d+\.\d+(?:\.\d+)?)", exe.parent.name)
    return m.group(1) if m else ""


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

    for letter in "CDEFGHIJKLMNOPQRSTUVWXYZ":
        drive = Path(f"{letter}:\\")
        if not drive.exists():
            continue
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

        ver = _probe_blender_version(exe)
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

    for letter in "CDEFGHIJKLMNOPQRSTUVWXYZ":
        bf_root = Path(f"{letter}:\\Program Files\\Blender Foundation")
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
        if entry:
            _add(Path(entry) / "blender.exe")

    found.sort(key=lambda item: item["_sort"], reverse=True)
    return [
        {"path": item["path"], "label": item["label"], "version": item["version"]}
        for item in found
    ]


# ------------------------------------------------------------------
# Settings, Projects & History
# ------------------------------------------------------------------
def load_settings() -> dict[str, Any]:
    ensure_directories()
    settings = dict(DEFAULT_SETTINGS)
    stored: dict[str, Any] = {}
    migrated = False
    if SETTINGS_FILE.exists():
        try:
            loaded = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                stored = loaded
                settings.update(stored)
        except Exception:
            pass

    # Auto-detect newest blender_path unless custom
    raw_blender = str(settings.get("blender_path") or "").strip()
    is_custom_blender = bool(stored.get("blender_path_custom"))
    if not is_custom_blender or not raw_blender or not Path(raw_blender).is_file():
        installs = detect_blender_installations()
        if installs and installs[0]["path"] != raw_blender:
            settings["blender_path"] = installs[0]["path"]
            settings["blender_path_custom"] = False
            migrated = True

    # Keep output_base_dir pointing to MultiTool/renders unless custom
    raw_out = str(settings.get("output_base_dir") or "").strip()
    is_custom_out = bool(stored.get("output_base_dir_custom"))
    if not raw_out or not is_custom_out:
        if raw_out != str(DEFAULT_OUTPUT_DIR):
            migrated = True
        settings["output_base_dir"] = str(DEFAULT_OUTPUT_DIR)
        settings["output_base_dir_custom"] = False
    else:
        try:
            Path(raw_out).mkdir(parents=True, exist_ok=True)
        except Exception:
            settings["output_base_dir"] = str(DEFAULT_OUTPUT_DIR)
            settings["output_base_dir_custom"] = False
            migrated = True

    # Keep save_dir pointing to MultiTool/transcripts unless custom
    raw_save_dir = str(settings.get("save_dir") or "").strip()
    is_custom_save = bool(stored.get("save_dir_custom"))
    if not raw_save_dir or not is_custom_save:
        if raw_save_dir != str(DEFAULT_TRANSCRIPTS_DIR):
            migrated = True
        settings["save_dir"] = str(DEFAULT_TRANSCRIPTS_DIR)
        settings["save_dir_custom"] = False
    else:
        try:
            Path(raw_save_dir).mkdir(parents=True, exist_ok=True)
        except Exception:
            settings["save_dir"] = str(DEFAULT_TRANSCRIPTS_DIR)
            settings["save_dir_custom"] = False
            migrated = True

    if settings.get("active_tool") not in ("render", "transcriber"):
        settings["active_tool"] = "render"

    if migrated and SETTINGS_FILE.exists():
        try:
            _write_json_atomic(SETTINGS_FILE, settings)
        except Exception:
            pass
    return settings


def save_settings(settings: dict[str, Any]) -> dict[str, Any]:
    ensure_directories()
    merged = dict(DEFAULT_SETTINGS)
    merged.update(settings)
    _write_json_atomic(SETTINGS_FILE, merged)
    return merged


def load_projects() -> list[dict[str, Any]]:
    ensure_directories()
    if not PROJECTS_FILE.exists():
        return []
    try:
        data = json.loads(PROJECTS_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def save_projects(items: list[dict[str, Any]]) -> None:
    ensure_directories()
    _write_json_atomic(PROJECTS_FILE, items)


def load_history() -> list[dict[str, Any]]:
    ensure_directories()
    if not HISTORY_FILE.exists():
        return []
    try:
        data = json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def save_history(items: list[dict[str, Any]]) -> None:
    ensure_directories()
    _write_json_atomic(HISTORY_FILE, items)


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
    show_spk = bool(speakers) and (
        len(speakers) >= 2 or has_custom_speaker_names(speakers)
    )

    if fmt == "srt":
        if not segments:
            return f"1\n00:00:00,000 --> 00:00:05,000\n{text}\n"
        lines: list[str] = []
        for idx, seg in enumerate(segments, start=1):
            start = format_timestamp_srt(float(seg.get("start", 0.0)))
            end = format_timestamp_srt(float(seg.get("end", 0.0)))
            seg_text = (seg.get("text") or "").strip()
            spk_id = seg.get("speaker")
            if show_spk and spk_id and spk_id in speakers:
                seg_text = f"{speakers[spk_id]}: {seg_text}"
            lines.append(f"{idx}\n{start} --> {end}\n{seg_text}\n")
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
                ts_start = format_timestamp_short(float(seg.get("start", 0.0)))
                ts_end = format_timestamp_short(float(seg.get("end", 0.0)))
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
            seg_text = (seg.get("text") or "").strip()
            if not seg_text:
                continue
            ts_start = format_timestamp_short(float(seg.get("start", 0.0)))
            ts_end = format_timestamp_short(float(seg.get("end", 0.0)))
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
    cleaned = "".join("_" if ch in invalid else ch for ch in name).strip().strip(".")
    cleaned = cleaned[:100] or "item"
    stem = cleaned.split(".")[0].upper()
    if stem in _WIN_RESERVED_NAMES:
        cleaned = f"_{cleaned}"
    return cleaned
