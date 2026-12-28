"""Theme discovery/import, custom font loading/caching, and safe folder opening."""
from __future__ import annotations

import base64
import os
import re
import shutil
import threading
from pathlib import Path
from typing import Any

from ..config import (
    DEFAULT_OUTPUT_DIR,
    DEFAULT_TRANSCRIPTS_DIR,
    FONTS_DIR,
    THEMES_DIR,
    ensure_directories,
    resolve_effective_dir,
)

FONT_EXTENSIONS = {".ttf", ".otf", ".woff2", ".woff"}
MAX_FONT_BYTES = 16 * 1024 * 1024  # 16 MB safety cap per font file
MAX_THEME_BYTES = 2 * 1024 * 1024  # 2 MB safety cap per CSS theme file
BUILTIN_THEME_IDS = {
    "deep-slate",
    "obsidian-mono",
    "midnight-violet",
    "cyber",
    "detroit",
    "fox",
    "frutiger-aero",
    "marathone",
    "spider-verse",
    "subject-a34",
}


class AppearanceService:
    """Manages CSS themes, custom fonts (with mtime cache), and folder actions."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._fonts_cache: dict[str, tuple[int, int, dict[str, Any]]] = {}

    def get_themes(self) -> list[dict[str, Any]]:
        ensure_directories()
        themes: list[dict[str, Any]] = []
        for css_file in sorted(THEMES_DIR.glob("*.css")):
            try:
                content = css_file.read_text(encoding="utf-8")
            except Exception:
                continue
            theme_id = css_file.stem
            name_match = re.search(r"@name:\s*([^\n*]+)", content)
            desc_match = re.search(r"@desc:\s*([^\n*]+)", content)
            cat_match = re.search(r"@category:\s*([^\n*]+)", content)
            accent_match = re.search(r"--accent:\s*([^;]+);", content)
            bg_match = re.search(r"--bg-app:\s*([^;]+);", content)
            category = cat_match.group(1).strip().lower() if cat_match else "custom"
            if category not in ("standard", "style", "custom"):
                category = "custom"
            themes.append(
                {
                    "id": theme_id,
                    "name": name_match.group(1).strip() if name_match else theme_id,
                    "desc": desc_match.group(1).strip() if desc_match else "",
                    "category": category,
                    "accent": accent_match.group(1).strip() if accent_match else "#3b82f6",
                    "bg": bg_match.group(1).strip() if bg_match else "#080c14",
                    "css": content,
                }
            )
        return themes

    def import_theme_files(self, paths: list[str] | tuple[str, ...]) -> dict[str, Any]:
        ensure_directories()
        added: list[str] = []
        skipped: list[str] = []
        for src_str in paths:
            src = Path(src_str)
            if not src.is_file() or src.suffix.lower() != ".css":
                continue
            try:
                st_size = src.stat().st_size
                if st_size <= 0 or st_size > MAX_THEME_BYTES:
                    skipped.append(src.name)
                    continue
                src.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                skipped.append(src.name)
                continue
            dst = THEMES_DIR / src.name
            try:
                if src.resolve() == dst.resolve():
                    added.append(dst.name)
                    continue
            except OSError:
                pass
            # Do not silently overwrite built-in themes; pick a custom suffix
            if dst.stem.lower() in BUILTIN_THEME_IDS:
                idx = 1
                while True:
                    cand = THEMES_DIR / f"{dst.stem}-custom{'' if idx == 1 else f'-{idx}'}.css"
                    if not cand.exists():
                        dst = cand
                        break
                    idx += 1
            try:
                shutil.copy2(src, dst)
                added.append(dst.name)
            except OSError:
                skipped.append(src.name)
        themes = self.get_themes()
        return {"ok": True, "added": added, "skipped": skipped, "themes": themes}

    def get_fonts(self) -> list[dict[str, Any]]:
        ensure_directories()
        fonts: list[dict[str, Any]] = []
        seen_names: set[str] = set()
        for f in sorted(FONTS_DIR.iterdir()):
            if not f.is_file() or f.suffix.lower() not in FONT_EXTENSIONS:
                continue
            seen_names.add(f.name)
            try:
                st = f.stat()
                if st.st_size <= 0 or st.st_size > MAX_FONT_BYTES:
                    continue
                mtime_ns = st.st_mtime_ns
                size = st.st_size
                with self._lock:
                    cached = self._fonts_cache.get(f.name)
                if cached and cached[0] == mtime_ns and cached[1] == size:
                    fonts.append(dict(cached[2]))
                    continue

                raw = f.read_bytes()
                b64 = base64.b64encode(raw).decode("ascii")
                mime = {
                    ".ttf": "font/ttf",
                    ".otf": "font/otf",
                    ".woff2": "font/woff2",
                    ".woff": "font/woff",
                }.get(f.suffix.lower(), "application/octet-stream")
                family = re.sub(r"[_-]+", " ", f.stem).strip() or f.stem
                entry = {
                    "id": f"custom:{f.name}",
                    "filename": f.name,
                    "family": family,
                    "data_url": f"data:{mime};base64,{b64}",
                }
                with self._lock:
                    self._fonts_cache[f.name] = (mtime_ns, size, entry)
                fonts.append(dict(entry))
            except Exception:
                continue

        with self._lock:
            for stale in list(self._fonts_cache.keys()):
                if stale not in seen_names:
                    self._fonts_cache.pop(stale, None)
        return fonts

    def upload_font_files(self, paths: list[str] | tuple[str, ...]) -> dict[str, Any]:
        ensure_directories()
        added: list[str] = []
        errors: list[str] = []
        for src_str in paths:
            src = Path(src_str)
            if not src.is_file() or src.suffix.lower() not in FONT_EXTENSIONS:
                continue
            try:
                st_size = src.stat().st_size
                if st_size <= 0:
                    errors.append(f"{src.name}: файл пуст")
                    continue
                if st_size > MAX_FONT_BYTES:
                    errors.append(f"{src.name}: файл больше 16 МБ")
                    continue
            except OSError:
                continue
            dst = FONTS_DIR / src.name
            try:
                if src.resolve() == dst.resolve():
                    added.append(dst.name)
                    continue
            except OSError:
                pass
            try:
                shutil.copy2(src, dst)
                with self._lock:
                    self._fonts_cache.pop(dst.name, None)
                added.append(dst.name)
            except OSError as exc:
                errors.append(f"{src.name}: {exc}")
        fonts = self.get_fonts()
        if not added and errors:
            return {"ok": False, "error": "; ".join(errors), "errors": errors, "fonts": fonts}
        return {"ok": True, "added": added, "errors": errors, "fonts": fonts}

    def delete_font_file(self, filename: str) -> tuple[bool, str, str]:
        safe_name = Path(filename).name
        target = FONTS_DIR / safe_name
        if target.exists() and target.is_file():
            try:
                target.unlink()
            except Exception as exc:
                return False, f"custom:{safe_name}", str(exc)
        with self._lock:
            self._fonts_cache.pop(safe_name, None)
        return True, f"custom:{safe_name}", ""

    def open_folder(self, target_or_key: str, settings: dict[str, Any]) -> dict[str, Any]:
        ensure_directories()
        raw = str(target_or_key or "").strip()
        if not raw:
            return {"ok": False, "error": "Путь к папке не указан"}

        if raw == "themes":
            target = THEMES_DIR
            target.mkdir(parents=True, exist_ok=True)
        elif raw == "fonts":
            target = FONTS_DIR
            target.mkdir(parents=True, exist_ok=True)
        elif raw == "output":
            target = resolve_effective_dir(settings.get("output_base_dir"), DEFAULT_OUTPUT_DIR)
        elif raw in ("save_dir", "transcripts"):
            target = resolve_effective_dir(settings.get("save_dir"), DEFAULT_TRANSCRIPTS_DIR)
        else:
            # Never auto-create arbitrary user paths (could be a file path or typo)
            target = Path(raw)
            if not target.exists():
                return {"ok": False, "error": f"Папка не найдена: {raw}"}
            if target.is_file():
                target = target.parent

        if not target.is_dir():
            return {"ok": False, "error": f"Папка не найдена: {raw}"}

        try:
            if os.name == "nt":
                os.startfile(str(target.resolve()), "explore")  # type: ignore[attr-defined]
            return {"ok": True, "path": str(target)}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
