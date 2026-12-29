"""Persistent multi-tool usage statistics service (data/stats.json)."""
from __future__ import annotations

import copy
import json
import math
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

from ..config import STATS_FILE, ensure_directories, write_json_atomic


def _default_stats_data() -> dict[str, dict[str, Any]]:
    return {
        "render": {
            "frames_rendered": 0,
            "render_time_sec": 0.0,
            "scenes_rendered": 0,
            "jobs_completed": 0,
            "partial_frames_rendered": 0,
            "projects_count": 0,
        },
        "transcriber": {
            "total_count": 0,
            "mic_count": 0,
            "file_count": 0,
            "total_words": 0,
            "total_sec": 0.0,
            "language_counts": {},
            "dictation_count": 0,
            "dictation_words": 0,
            "dictation_sec": 0.0,
            "telegram_count": 0,
        },
        "viewer": {
            "images_opened": 0,
            "hdr_opened": 0,
            "sequences_loaded": 0,
            "sequence_frames_loaded": 0,
            "ab_pairs_opened": 0,
        },
        "converter": {
            "images_converted": 0,
            "videos_encoded": 0,
            "audio_converted": 0,
            "bg_removed": 0,
            "palettes_extracted": 0,
            "output_bytes": 0,
            "encode_time_sec": 0.0,
        },
        "upscaler": {
            "images_upscaled": 0,
            "output_megapixels": 0.0,
            "faces_restored": 0,
            "upscale_time_sec": 0.0,
        },
    }


def _default_meta() -> dict[str, bool]:
    return {
        "transcriber_seeded": False,
        "render_projects_seeded": False,
    }


def _merge_loaded_stats(raw: Any) -> dict[str, dict[str, Any]]:
    base = _default_stats_data()
    if not isinstance(raw, dict):
        return base
    for tool_key, defaults in base.items():
        section = raw.get(tool_key)
        if not isinstance(section, dict):
            continue
        for field, def_val in defaults.items():
            val = section.get(field)
            if val is None:
                continue
            try:
                if isinstance(def_val, dict):
                    if isinstance(val, dict):
                        cleaned_map: dict[str, int] = {}
                        for k, v in val.items():
                            k_clean = str(k or "").strip().upper()[:12]
                            if not k_clean:
                                continue
                            try:
                                iv = int(v)
                                if iv > 0:
                                    cleaned_map[k_clean] = iv
                            except (TypeError, ValueError):
                                continue
                        defaults[field] = cleaned_map
                elif isinstance(def_val, float):
                    parsed = float(val)
                    if math.isfinite(parsed) and parsed >= 0:
                        defaults[field] = round(parsed, 3)
                else:
                    parsed_int = int(val)
                    if parsed_int >= 0:
                        defaults[field] = parsed_int
            except (TypeError, ValueError, OverflowError):
                continue
    return base


def _merge_loaded_meta(raw: Any) -> dict[str, bool]:
    meta = _default_meta()
    if not isinstance(raw, dict):
        return meta
    raw_meta = raw.get("_meta")
    if not isinstance(raw_meta, dict):
        return meta
    for key in meta:
        if key in raw_meta:
            meta[key] = bool(raw_meta[key])
    return meta


class StatsService:
    """Thread-safe persistent usage statistics across all MultiTool instruments."""

    def __init__(self, host_api: Any = None, *, stats_file: Path | None = None) -> None:
        self._api = host_api
        self._path = Path(stats_file) if stats_file is not None else STATS_FILE
        self._lock = threading.RLock()
        self._meta: dict[str, bool] = _default_meta()
        self._data: dict[str, dict[str, Any]] = self._load()

    def _load(self) -> dict[str, dict[str, Any]]:
        ensure_directories()
        if not self._path.is_file():
            self._meta = _default_meta()
            return _default_stats_data()
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
            self._meta = _merge_loaded_meta(raw)
            return _merge_loaded_stats(raw)
        except json.JSONDecodeError:
            try:
                stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
                backup = self._path.with_name(f"stats.corrupt.{stamp}.json.bak")
                if not backup.exists():
                    backup.write_bytes(self._path.read_bytes())
            except Exception:
                pass
            self._meta = _default_meta()
            return _default_stats_data()
        except Exception:
            self._meta = _default_meta()
            return _default_stats_data()

    def _save_locked(self) -> None:
        try:
            payload: dict[str, Any] = copy.deepcopy(self._data)
            payload["_meta"] = dict(self._meta)
            write_json_atomic(self._path, payload, compact=False, do_fsync=False)
        except Exception:
            pass

    def _notify(self) -> None:
        if self._api is not None and hasattr(self._api, "emit_stats_updated"):
            try:
                self._api.emit_stats_updated()
            except Exception:
                pass

    # ------------------------------------------------------------------
    # One-Time Migration From Legacy Mutable Lists
    # ------------------------------------------------------------------
    def seed_transcriber_from_history(self, history_stats: dict[str, Any] | None) -> None:
        """Seed persistent transcriber totals once from existing history for pre-upgrade users."""
        with self._lock:
            if self._meta.get("transcriber_seeded"):
                return
            sec = self._data["transcriber"]
            already_has = any(
                (
                    int(sec.get("total_count") or 0) > 0,
                    int(sec.get("mic_count") or 0) > 0,
                    int(sec.get("file_count") or 0) > 0,
                    int(sec.get("total_words") or 0) > 0,
                    float(sec.get("total_sec") or 0.0) > 0.0,
                )
            )
            tr_hist = dict(history_stats or {})
            if not already_has and (
                int(tr_hist.get("total_count") or 0) > 0
                or int(tr_hist.get("total_words") or 0) > 0
                or float(tr_hist.get("total_sec") or 0.0) > 0.0
            ):
                sec["total_count"] = max(0, int(tr_hist.get("total_count") or 0))
                sec["mic_count"] = max(0, int(tr_hist.get("mic_count") or 0))
                sec["file_count"] = max(0, int(tr_hist.get("file_count") or 0))
                sec["total_words"] = max(0, int(tr_hist.get("total_words") or 0))
                sec["total_sec"] = round(max(0.0, float(tr_hist.get("total_sec") or 0.0)), 2)

                raw_langs = tr_hist.get("language_counts")
                lang_map: dict[str, int] = dict(sec.get("language_counts") or {})
                if isinstance(raw_langs, dict) and raw_langs:
                    for k, v in raw_langs.items():
                        k_clean = str(k or "").strip().upper()[:12]
                        if k_clean and int(v or 0) > 0:
                            lang_map[k_clean] = lang_map.get(k_clean, 0) + int(v)
                else:
                    top_lang = str(tr_hist.get("top_lang") or "").strip().upper()[:12]
                    if top_lang and top_lang != "-":
                        lang_map[top_lang] = lang_map.get(top_lang, 0) + max(1, sec["total_count"])
                sec["language_counts"] = lang_map

            self._meta["transcriber_seeded"] = True
            self._save_locked()

    def seed_render_projects(self, projects_count: int) -> None:
        """Seed persistent render projects counter once from existing projects list."""
        with self._lock:
            if self._meta.get("render_projects_seeded"):
                return
            cnt = max(0, int(projects_count or 0))
            if int(self._data["render"].get("projects_count") or 0) == 0 and cnt > 0:
                self._data["render"]["projects_count"] = cnt
            self._meta["render_projects_seeded"] = True
            self._save_locked()

    # ------------------------------------------------------------------
    # Recording Methods
    # ------------------------------------------------------------------
    def record_render_project(self, count: int = 1) -> None:
        c = max(0, int(count or 0))
        if c == 0:
            return
        with self._lock:
            self._data["render"]["projects_count"] += c
            self._meta["render_projects_seeded"] = True
            self._save_locked()
        self._notify()

    def record_render_scene(
        self,
        frames: int,
        elapsed_sec: float,
        *,
        partial: bool = False,
    ) -> None:
        f = max(0, int(frames or 0))
        el = max(0.0, float(elapsed_sec or 0.0))
        if f == 0 and el == 0.0:
            return
        with self._lock:
            sec = self._data["render"]
            sec["frames_rendered"] += f
            sec["render_time_sec"] = round(sec["render_time_sec"] + el, 2)
            if partial:
                sec["partial_frames_rendered"] += f
            else:
                sec["scenes_rendered"] += 1
            self._save_locked()
        self._notify()

    def record_render_partial_progress(self, frames: int, elapsed_sec: float) -> None:
        """Record frames already rendered before a render was stopped or failed mid-scene."""
        f = max(0, int(frames or 0))
        el = max(0.0, float(elapsed_sec or 0.0))
        if f == 0 and el == 0.0:
            return
        with self._lock:
            sec = self._data["render"]
            sec["frames_rendered"] += f
            sec["render_time_sec"] = round(sec["render_time_sec"] + el, 2)
            self._save_locked()
        self._notify()

    def record_render_job(self, completed_scenes: int = 1) -> None:
        if int(completed_scenes or 0) <= 0:
            return
        with self._lock:
            self._data["render"]["jobs_completed"] += 1
            self._save_locked()
        self._notify()

    def record_transcription(
        self,
        *,
        source_type: str = "mic",
        words: int = 0,
        duration_sec: float = 0.0,
        language: str = "",
        count: int = 1,
    ) -> None:
        st = str(source_type or "").strip().lower()
        c = max(0, int(count or 0))
        w = max(0, int(words or 0))
        d = max(0.0, float(duration_sec or 0.0))
        lang = str(language or "").strip().upper()[:12]
        if c == 0 and w == 0 and d == 0.0 and not lang:
            return
        with self._lock:
            sec = self._data["transcriber"]
            sec["total_count"] += c
            if st == "mic":
                sec["mic_count"] += c
            elif st == "file":
                sec["file_count"] += c
            elif st == "telegram":
                sec["telegram_count"] += c
            sec["total_words"] += w
            sec["total_sec"] = round(sec["total_sec"] + d, 2)
            if lang:
                lang_map = sec.setdefault("language_counts", {})
                if not isinstance(lang_map, dict):
                    lang_map = {}
                    sec["language_counts"] = lang_map
                if c > 0 or not lang_map:
                    lang_map[lang] = int(lang_map.get(lang, 0)) + max(1, c)
            self._meta["transcriber_seeded"] = True
            self._save_locked()
        self._notify()

    def record_dictation(self, words: int, duration_sec: float, *, language: str = "") -> None:
        w = max(0, int(words or 0))
        d = max(0.0, float(duration_sec or 0.0))
        lang = str(language or "").strip().upper()[:12]
        with self._lock:
            sec = self._data["transcriber"]
            sec["dictation_count"] += 1
            sec["dictation_words"] += w
            sec["dictation_sec"] = round(sec["dictation_sec"] + d, 2)
            if lang:
                lang_map = sec.setdefault("language_counts", {})
                if not isinstance(lang_map, dict):
                    lang_map = {}
                    sec["language_counts"] = lang_map
                lang_map[lang] = int(lang_map.get(lang, 0)) + 1
            self._save_locked()
        self._notify()

    def record_telegram_whisper(self) -> None:
        with self._lock:
            self._data["transcriber"]["telegram_count"] += 1
            self._save_locked()
        self._notify()

    def record_viewer_image(
        self,
        count: int = 1,
        *,
        is_ab_pair: bool = False,
        is_hdr: bool = False,
    ) -> None:
        c = max(0, int(count or 0))
        if c == 0 and not is_ab_pair and not is_hdr:
            return
        with self._lock:
            sec = self._data["viewer"]
            sec["images_opened"] += c
            if is_hdr:
                sec["hdr_opened"] += max(1, c)
            if is_ab_pair:
                sec["ab_pairs_opened"] += 1
            self._save_locked()
        self._notify()

    def record_viewer_sequence(self, frame_count: int) -> None:
        fc = max(0, int(frame_count or 0))
        with self._lock:
            sec = self._data["viewer"]
            sec["sequences_loaded"] += 1
            sec["sequence_frames_loaded"] += fc
            self._save_locked()
        self._notify()

    def record_converter_images(
        self,
        count: int,
        *,
        bg_removed: int = 0,
        output_bytes: int = 0,
    ) -> None:
        c = max(0, int(count or 0))
        bg = max(0, int(bg_removed or 0))
        ob = max(0, int(output_bytes or 0))
        if c == 0 and bg == 0 and ob == 0:
            return
        with self._lock:
            sec = self._data["converter"]
            sec["images_converted"] += c
            sec["bg_removed"] += bg
            sec["output_bytes"] += ob
            self._save_locked()
        self._notify()

    def record_converter_video(
        self,
        *,
        output_bytes: int = 0,
        elapsed_sec: float = 0.0,
        is_audio: bool = False,
    ) -> None:
        ob = max(0, int(output_bytes or 0))
        el = max(0.0, float(elapsed_sec or 0.0))
        with self._lock:
            sec = self._data["converter"]
            if is_audio:
                sec["audio_converted"] += 1
            else:
                sec["videos_encoded"] += 1
            sec["output_bytes"] += ob
            sec["encode_time_sec"] = round(sec["encode_time_sec"] + el, 2)
            self._save_locked()
        self._notify()

    def record_converter_audio(self, count: int, *, output_bytes: int = 0) -> None:
        c = max(0, int(count or 0))
        ob = max(0, int(output_bytes or 0))
        if c == 0 and ob == 0:
            return
        with self._lock:
            sec = self._data["converter"]
            sec["audio_converted"] += c
            sec["output_bytes"] += ob
            self._save_locked()
        self._notify()

    def record_converter_palette(self) -> None:
        with self._lock:
            self._data["converter"]["palettes_extracted"] += 1
            self._save_locked()
        self._notify()

    def record_upscaler_batch(
        self,
        count: int,
        *,
        megapixels: float = 0.0,
        faces_restored: int = 0,
        elapsed_sec: float = 0.0,
    ) -> None:
        c = max(0, int(count or 0))
        mp = max(0.0, float(megapixels or 0.0))
        fr = max(0, int(faces_restored or 0))
        el = max(0.0, float(elapsed_sec or 0.0))
        if c == 0 and mp == 0.0 and fr == 0:
            return
        with self._lock:
            sec = self._data["upscaler"]
            sec["images_upscaled"] += c
            sec["output_megapixels"] = round(sec["output_megapixels"] + mp, 2)
            sec["faces_restored"] += fr
            sec["upscale_time_sec"] = round(sec["upscale_time_sec"] + el, 2)
            self._save_locked()
        self._notify()

    # ------------------------------------------------------------------
    # Snapshot & Reset
    # ------------------------------------------------------------------
    def get_snapshot(
        self,
        *,
        transcriber_history_stats: dict[str, Any] | None = None,
        projects_count: int | None = None,
    ) -> dict[str, Any]:
        # Deprecated kwargs are intentionally ignored: all counters live persistently
        # in data/stats.json and never reset when history or project lists are cleared.
        _ = (transcriber_history_stats, projects_count)
        with self._lock:
            snap = copy.deepcopy(self._data)

        tr_sec = snap["transcriber"]
        lang_counts = tr_sec.get("language_counts")
        top_lang = "-"
        if isinstance(lang_counts, dict) and lang_counts:
            best_lang = max(lang_counts.items(), key=lambda kv: int(kv[1] or 0))[0]
            if best_lang:
                top_lang = str(best_lang)

        tr_out = {
            "total_count": int(tr_sec.get("total_count") or 0),
            "mic_count": int(tr_sec.get("mic_count") or 0),
            "file_count": int(tr_sec.get("file_count") or 0),
            "total_words": int(tr_sec.get("total_words") or 0),
            "total_sec": round(float(tr_sec.get("total_sec") or 0.0), 1),
            "top_lang": top_lang,
            "dictation_count": int(tr_sec.get("dictation_count") or 0),
            "dictation_words": int(tr_sec.get("dictation_words") or 0),
            "dictation_sec": round(float(tr_sec.get("dictation_sec") or 0.0), 1),
            "telegram_count": int(tr_sec.get("telegram_count") or 0),
        }

        snap["render"]["projects_count"] = max(0, int(snap["render"].get("projects_count") or 0))
        snap["transcriber"] = tr_out

        # Keep top-level transcriber keys for backwards compatibility
        return {
            "total_count": tr_out["total_count"],
            "mic_count": tr_out["mic_count"],
            "file_count": tr_out["file_count"],
            "total_words": tr_out["total_words"],
            "total_sec": tr_out["total_sec"],
            "top_lang": tr_out["top_lang"],
            "tools": snap,
        }

    def reset(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            self._data = _default_stats_data()
            self._meta = {
                "transcriber_seeded": True,
                "render_projects_seeded": True,
            }
            self._save_locked()
            snap = copy.deepcopy(self._data)
        self._notify()
        return snap
