from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
THEMES_DIR = BASE_DIR / "themes"
FONTS_DIR = BASE_DIR / "fonts"
DEFAULT_TRANSCRIPTS_DIR = BASE_DIR / "transcripts"
RECORDINGS_DIR = DATA_DIR / "recordings"

SETTINGS_FILE = DATA_DIR / "settings.json"
HISTORY_FILE = DATA_DIR / "history.json"

DEFAULT_SETTINGS: dict[str, Any] = {
    "save_dir": str(DEFAULT_TRANSCRIPTS_DIR),
    "auto_save": False,
    "auto_save_format": "txt",  # txt | md | srt
    "model": "large-v3-turbo",
    "language": "auto",  # auto | ru | en
    "device": "auto",  # auto | cuda | cpu
    "compute_type": "auto",  # auto | float16 | int8
    "beam_size": 5,
    "vad_filter": True,
    "realtime_enabled": True,
    "mic_device": None,  # None = system default
    "theme": "deep-slate",
    "accent_color": None,  # None = theme default, or color key like "blue", "sky", "violet"
    "accent_shade": 500,   # 400 | 500 | 600
    "ui_scale": 100,  # 85..130 (%)
    "transcript_font_size": 16,  # 12..28 (px)
    "transcript_line_height": 1.65,
    "ui_font": "system",
    "transcript_font": "system",
    "replacements_enabled": True,
    "word_replacements": [],  # [{"find": "...", "replace": "..."}]
    "hotkey_enabled": False,
    "hotkey_combo": "ctrl+alt+r",
    "hotkey_auto_copy": True,
    "show_timestamps": False,
}


def ensure_directories() -> None:
    for d in (DATA_DIR, THEMES_DIR, FONTS_DIR, DEFAULT_TRANSCRIPTS_DIR, RECORDINGS_DIR):
        d.mkdir(parents=True, exist_ok=True)


def load_settings() -> dict[str, Any]:
    ensure_directories()
    settings = dict(DEFAULT_SETTINGS)
    if SETTINGS_FILE.exists():
        try:
            stored = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
            if isinstance(stored, dict):
                settings.update(stored)
        except Exception:
            pass
    # Ensure save_dir exists
    save_dir = Path(settings.get("save_dir") or DEFAULT_TRANSCRIPTS_DIR)
    try:
        save_dir.mkdir(parents=True, exist_ok=True)
    except Exception:
        settings["save_dir"] = str(DEFAULT_TRANSCRIPTS_DIR)
        DEFAULT_TRANSCRIPTS_DIR.mkdir(parents=True, exist_ok=True)
    return settings


def save_settings(settings: dict[str, Any]) -> dict[str, Any]:
    ensure_directories()
    merged = dict(DEFAULT_SETTINGS)
    merged.update(settings)
    SETTINGS_FILE.write_text(
        json.dumps(merged, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return merged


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
    HISTORY_FILE.write_text(
        json.dumps(items, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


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


def build_export_content(item: dict[str, Any], fmt: str) -> str:
    fmt = fmt.lower().lstrip(".")
    text = (item.get("text") or "").strip()
    segments = item.get("segments") or []

    if fmt == "srt":
        if not segments:
            return f"1\n00:00:00,000 --> 00:00:05,000\n{text}\n"
        lines: list[str] = []
        for idx, seg in enumerate(segments, start=1):
            start = format_timestamp_srt(float(seg.get("start", 0.0)))
            end = format_timestamp_srt(float(seg.get("end", 0.0)))
            seg_text = (seg.get("text") or "").strip()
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
        parts = [f"# {title}", "", meta, "", text]
        if segments:
            parts.extend(["", "## Таймкоды", ""])
            for seg in segments:
                ts = format_timestamp_short(float(seg.get("start", 0.0)))
                parts.append(f"- **[{ts}]** {(seg.get('text') or '').strip()}")
        return "\n".join(parts) + "\n"

    # Default: txt
    return text + "\n"


def sanitize_filename(name: str) -> str:
    invalid = '<>:"/\\|?*'
    cleaned = "".join("_" if ch in invalid else ch for ch in name).strip().strip(".")
    return cleaned[:100] or "transcript"
