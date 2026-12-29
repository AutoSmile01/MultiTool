"""Voice Transcriber service: audio recording, live preview, Whisper + diarization, history, export."""
from __future__ import annotations

import copy
import re
import threading
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from ..audio_recorder import AudioRecorder
from ..config import (
    DEFAULT_TRANSCRIPTS_DIR,
    RECORDINGS_DIR,
    build_export_content,
    delete_history_item_segments,
    format_transcript_with_speakers,
    has_custom_speaker_names,
    load_history,
    load_history_item_segments,
    resolve_effective_dir,
    sanitize_filename,
    save_history,
    write_text_atomic,
)
from ..dictation_hud import DictationHUD
from ..transcriber import WhisperEngine
from ..window_utils import (
    get_foreground_window,
    get_theme_background_color,
    paste_text_to_active_window,
    play_dictation_sound,
)

MEDIA_EXTENSIONS = {
    ".mp3",
    ".wav",
    ".ogg",
    ".oga",
    ".flac",
    ".m4a",
    ".aac",
    ".wma",
    ".opus",
    ".mp4",
    ".mkv",
    ".mov",
    ".avi",
    ".webm",
}


class TranscriberService:
    """Manages recording, realtime preview, final Whisper transcription, history, and export."""

    _IDLE_UNLOAD_SEC = 300.0
    _VALID_EXPORT_FORMATS = {"txt", "md", "srt"}

    def __init__(self, host_api: Any) -> None:
        self._api = host_api
        self._lock = threading.RLock()
        self._history: list[dict[str, Any]] = load_history()
        self._recorder = AudioRecorder()
        self._engine = WhisperEngine()
        self._hardware_cache: dict[str, Any] | None = None
        self._transcribing = False
        self._starting_rec = False
        self._stopping_rec = False
        self._dictation_active = False
        self._dictation_transcribing = False
        self._dictation_hwnd = 0
        self._hud = DictationHUD()
        self._live_stop = threading.Event()
        self._live_lock = threading.Lock()
        self._append_target_id: str | None = None
        self._idle_unload_timer: threading.Timer | None = None
        self._cleanup_old_temp_recordings(max_age_sec=86400.0)

    def _cancel_idle_unload_timer(self) -> None:
        with self._lock:
            if self._idle_unload_timer is not None:
                try:
                    self._idle_unload_timer.cancel()
                except Exception:
                    pass
                self._idle_unload_timer = None

    def _schedule_idle_unload(self) -> None:
        with self._lock:
            if self._idle_unload_timer is not None:
                try:
                    self._idle_unload_timer.cancel()
                except Exception:
                    pass
            t = threading.Timer(self._IDLE_UNLOAD_SEC, self.unload_if_idle)
            t.daemon = True
            self._idle_unload_timer = t
            t.start()

    def unload_if_idle(self) -> bool:
        if self.is_busy():
            return False
        return self._engine.unload_if_idle()

    @staticmethod
    def _cleanup_old_temp_recordings(max_age_sec: float = 86400.0) -> int:
        removed = 0
        try:
            if not RECORDINGS_DIR.is_dir():
                return 0
            now = time.time()
            for pattern in ("rec_*.wav", "tg_*.*"):
                for f in RECORDINGS_DIR.glob(pattern):
                    try:
                        if not f.is_file():
                            continue
                        if max_age_sec <= 0.0 or (now - f.stat().st_mtime) >= max_age_sec:
                            f.unlink(missing_ok=True)
                            removed += 1
                    except OSError:
                        pass
            import shutil

            for d in RECORDINGS_DIR.glob("tg_exp_*"):
                try:
                    if not d.is_dir():
                        continue
                    if max_age_sec <= 0.0 or (now - d.stat().st_mtime) >= max_age_sec:
                        shutil.rmtree(d, ignore_errors=True)
                        removed += 1
                except OSError:
                    pass
        except OSError:
            pass
        return removed

    def clear_temp_recordings(self) -> dict[str, Any]:
        if self.is_busy():
            return {"ok": False, "error": "Нельзя очищать временные записи во время активной записи или расшифровки"}
        removed = self._cleanup_old_temp_recordings(max_age_sec=0.0)
        return {"ok": True, "removed": removed}

    def shutdown(self) -> None:
        self._cancel_idle_unload_timer()
        with self._live_lock:
            self._live_stop.set()
        try:
            self._hud.stop()
        except Exception:
            pass
        try:
            self._recorder.cancel()
        except Exception:
            pass
        try:
            self._engine.cancel()
        except Exception:
            pass
        try:
            self._engine.unload_if_idle()
        except Exception:
            pass

    def get_hardware_cached(self) -> dict[str, Any]:
        with self._lock:
            if self._hardware_cache is not None:
                return dict(self._hardware_cache)
        hw = self._engine.detect_hardware()
        with self._lock:
            self._hardware_cache = dict(hw)
        return hw

    def list_devices(self) -> list[dict[str, Any]]:
        return self._recorder.list_input_devices()

    def is_busy(self) -> bool:
        with self._lock:
            if (
                self._transcribing
                or self._starting_rec
                or self._stopping_rec
                or self._dictation_active
                or self._dictation_transcribing
            ):
                return True
        return bool(self._recorder.get_status().get("recording"))

    def is_dictation_active(self) -> bool:
        with self._lock:
            return bool(self._dictation_active or self._dictation_transcribing)

    def is_transcribing(self) -> bool:
        with self._lock:
            return bool(self._transcribing or self._dictation_transcribing)

    def get_recording_status(self) -> dict[str, Any]:
        return self._recorder.get_status()

    # ------------------------------------------------------------------
    # Helpers: Word Replacements, Hotwords & Saved File Sync
    # ------------------------------------------------------------------
    @staticmethod
    def apply_word_replacements(text: str, rules: list[dict[str, Any]]) -> str:
        if not text or not rules:
            return text
        out = text
        for rule in rules:
            find = str(rule.get("find") or "").strip()
            repl = str(rule.get("replace") or "")
            if not find:
                continue
            pattern = re.compile(re.escape(find), re.IGNORECASE)
            out = pattern.sub(lambda _m, r=repl: r, out)
        return out

    @classmethod
    def clean_dictation_text(
        cls,
        text: str,
        rules: list[dict[str, Any]] | None = None,
        *,
        replacements_enabled: bool = True,
        trailing_space: bool = False,
    ) -> str:
        out = str(text or "").strip()
        if not out:
            return ""
        if replacements_enabled and rules:
            out = cls.apply_word_replacements(out, rules)
        out = " ".join(out.split()).strip()
        if not out:
            return ""
        if trailing_space:
            out += " "
        return out

    @staticmethod
    def build_hotwords(settings: dict[str, Any]) -> str:
        if not settings.get("replacements_enabled", True):
            return ""
        rules = settings.get("word_replacements") or []
        terms: list[str] = []
        seen: set[str] = set()
        for rule in rules:
            term = str(rule.get("replace") or "").strip()
            key = term.lower()
            if term and key not in seen:
                seen.add(key)
                terms.append(term)
            if len(terms) >= 30:
                break
        return " ".join(terms)

    @staticmethod
    def _sync_saved_file(item: dict[str, Any]) -> None:
        saved_path = item.get("saved_path")
        if not saved_path:
            return
        p = Path(str(saved_path))
        if not p.exists():
            return
        try:
            ext = p.suffix.lstrip(".") or "txt"
            use_ts = bool(item.get("saved_include_timestamps", False))
            content = build_export_content(item, ext, include_timestamps=use_ts)
            write_text_atomic(p, content)
        except Exception:
            pass

    @classmethod
    def _write_item_to_save_dir(
        cls,
        item: dict[str, Any],
        fmt: str,
        save_dir_str: str,
        *,
        include_timestamps: bool = False,
    ) -> Path | None:
        try:
            save_dir = resolve_effective_dir(save_dir_str, DEFAULT_TRANSCRIPTS_DIR)
            fmt_clean = str(fmt or "txt").lower().lstrip(".")
            if fmt_clean not in cls._VALID_EXPORT_FORMATS:
                fmt_clean = "txt"
            stamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
            base = sanitize_filename(item.get("title") or "transcript")
            out_path = save_dir / f"{stamp}_{base}.{fmt_clean}"
            idx = 2
            while out_path.exists():
                out_path = save_dir / f"{stamp}_{base}_{idx}.{fmt_clean}"
                idx += 1
            content = build_export_content(item, fmt_clean, include_timestamps=include_timestamps)
            write_text_atomic(out_path, content)
            return out_path
        except Exception:
            return None

    # ------------------------------------------------------------------
    # History & Statistics
    # ------------------------------------------------------------------
    def _emit_stats_updated(self) -> None:
        if hasattr(self._api, "emit_stats_updated"):
            self._api.emit_stats_updated()
        else:
            self._api._emit(
                "stats_updated",
                {"stats": self.compute_history_stats()},
                target="settings",
            )

    def compute_history_stats(self, *, exclude_dictation: bool = False) -> dict[str, Any]:
        with self._lock:
            items = list(self._history)
        total_count = 0
        mic_count = 0
        file_count = 0
        total_words = 0
        total_sec = 0.0
        lang_counts: dict[str, int] = {}
        for i in items:
            st = i.get("source_type")
            if exclude_dictation and st == "dictation":
                continue
            total_count += 1
            if st == "mic":
                mic_count += 1
            elif st == "file":
                file_count += 1
            txt = str(i.get("text") or "").strip()
            if txt:
                total_words += len(txt.split())
            total_sec += float(i.get("duration") or 0.0)
            lang = str(i.get("language") or "").strip().upper()
            if lang:
                lang_counts[lang] = lang_counts.get(lang, 0) + 1
        top_lang = max(lang_counts.items(), key=lambda kv: kv[1])[0] if lang_counts else "-"
        return {
            "total_count": total_count,
            "mic_count": mic_count,
            "file_count": file_count,
            "total_words": total_words,
            "total_sec": round(total_sec, 1),
            "top_lang": top_lang,
            "language_counts": lang_counts,
        }

    def compact_history_list(self) -> list[dict[str, Any]]:
        with self._lock:
            items = list(self._history)
        compact: list[dict[str, Any]] = []
        for item in items:
            slim = {k: v for k, v in item.items() if k != "segments"}
            slim["has_segments"] = bool(
                item.get("segments") or item.get("segments_external") or item.get("has_segments")
            )
            compact.append(slim)
        return compact

    def get_history_item(self, item_id: str) -> dict[str, Any]:
        with self._lock:
            item = next((i for i in self._history if i.get("id") == item_id), None)
            if item is None:
                return {"ok": False, "error": "Запись не найдена"}
            item_copy = copy.deepcopy(item)
        if item_copy.get("segments_external") and not item_copy.get("segments"):
            item_copy["segments"] = load_history_item_segments(item_id) or []
        return {"ok": True, "item": item_copy}

    # ------------------------------------------------------------------
    # Recording & Realtime Preview
    # ------------------------------------------------------------------
    def _start_live_loop(self, append_to_id: str | None) -> None:
        with self._live_lock:
            self._live_stop.set()
            stop_event = threading.Event()
            self._live_stop = stop_event
        settings_snapshot = self._api.get_settings_snapshot()

        def loop() -> None:
            last_duration = 0.0
            hotwords = self.build_hotwords(settings_snapshot)
            initial_prompt = str(settings_snapshot.get("initial_prompt") or "")
            while not stop_event.is_set():
                wait_sec = min(4.0, max(1.8, last_duration * 0.05))
                if stop_event.wait(wait_sec):
                    break
                st = self._recorder.get_status()
                if not st.get("recording"):
                    break
                if st.get("paused"):
                    continue
                audio, dur, win_start = self._recorder.get_recent_audio(max_seconds=34.0)
                if dur < 0.8 or (dur - last_duration) < 0.6:
                    continue
                last_duration = dur
                try:
                    self._api._emit("live_state", {"busy": True})
                    live_text = self._engine.transcribe_live_chunk(
                        audio,
                        model_name=str(settings_snapshot.get("model", "large-v3-turbo")),
                        language=str(settings_snapshot.get("language", "auto")),
                        device=str(settings_snapshot.get("device", "auto")),
                        compute_type=str(settings_snapshot.get("compute_type", "auto")),
                        vad_filter=bool(settings_snapshot.get("vad_filter", True)),
                        initial_prompt=initial_prompt,
                        hotwords=hotwords,
                        stop_event=stop_event,
                        on_status=lambda msg: self._api._emit(
                            "live_state", {"busy": True, "message": msg}
                        ),
                    )
                    if stop_event.is_set():
                        break
                    if live_text and settings_snapshot.get("replacements_enabled", True):
                        rules = settings_snapshot.get("word_replacements") or []
                        if rules:
                            live_text = self.apply_word_replacements(live_text, rules)
                    if live_text:
                        display_text = f"... {live_text}" if win_start > 0.5 else live_text
                        self._api._emit(
                            "live_transcript",
                            {
                                "text": display_text,
                                "append_to_id": append_to_id,
                                "windowed": win_start > 0.5,
                            },
                        )
                except Exception:
                    pass
                finally:
                    if not stop_event.is_set():
                        self._api._emit("live_state", {"busy": False})

        threading.Thread(target=loop, daemon=True, name="MultiTool-LiveASR").start()

    def start_recording(self, append_to_id: str | None = None) -> dict[str, Any]:
        self._cancel_idle_unload_timer()
        with self._lock:
            if (
                self._transcribing
                or self._starting_rec
                or self._stopping_rec
                or self._dictation_active
                or self._dictation_transcribing
            ):
                return {"ok": False, "error": "Дождись окончания текущей расшифровки или диктовки"}
            if self._recorder.get_status().get("recording"):
                return {"ok": False, "error": "Запись уже идёт"}
            self._starting_rec = True
            self._append_target_id = append_to_id or None
            target_id = self._append_target_id

        cur_s = self._api.get_settings_snapshot()
        mic_id = cur_s.get("mic_device")
        mic_name = str(cur_s.get("mic_device_name") or "")
        try:
            self._recorder.start(
                device=int(mic_id) if mic_id is not None else None,
                device_name=mic_name,
            )
            if cur_s.get("realtime_enabled", True):
                self._start_live_loop(target_id)
            return {"ok": True, "append_to_id": target_id}
        except Exception as exc:
            with self._lock:
                self._append_target_id = None
            return {"ok": False, "error": f"Не удалось открыть микрофон: {exc}"}
        finally:
            with self._lock:
                self._starting_rec = False

    def pause_recording(self) -> dict[str, Any]:
        paused = self._recorder.pause()
        return {"ok": True, "paused": paused}

    def cancel_recording(self) -> dict[str, Any]:
        with self._lock:
            if self._dictation_active or self._dictation_transcribing:
                return {"ok": False, "error": "Сейчас активна диктовка"}
            self._append_target_id = None
        with self._live_lock:
            self._live_stop.set()
        self._recorder.cancel()
        return {"ok": True}

    def stop_recording_and_transcribe(self, from_hotkey: bool = False) -> dict[str, Any]:
        with self._live_lock:
            self._live_stop.set()
        with self._lock:
            if self._stopping_rec:
                return {"ok": False, "error": "Остановка записи уже выполняется"}
            if self._transcribing or self._dictation_active or self._dictation_transcribing:
                return {"ok": False, "error": "Уже идёт расшифровка или диктовка"}
            self._stopping_rec = True
            append_to_id = self._append_target_id
            self._append_target_id = None

        wav_path: Path | None = None
        try:
            try:
                wav_path, _duration = self._recorder.stop_and_save()
            except Exception as exc:
                return {"ok": False, "error": str(exc)}

            cur_s = self._api.get_settings_snapshot()
            title = f"Запись {datetime.now().strftime('%d.%m %H:%M')}"
            res = self._start_transcription_job(
                audio_path=wav_path,
                title=title,
                source_type="mic",
                source_name=wav_path.name,
                auto_copy=from_hotkey and bool(cur_s.get("hotkey_auto_copy")),
                append_to_id=append_to_id,
                cleanup_temp_audio=True,
                from_stopping=True,
            )
            if not res.get("ok") and wav_path is not None:
                try:
                    wav_path.unlink(missing_ok=True)
                except OSError:
                    pass
            return res
        finally:
            with self._lock:
                self._stopping_rec = False

    def transcribe_file_path(self, file_path: str) -> dict[str, Any]:
        if self._recorder.get_status().get("recording"):
            return {"ok": False, "error": "Сначала останови или отмени текущую запись"}
        with self._lock:
            if (
                self._transcribing
                or self._starting_rec
                or self._stopping_rec
                or self._dictation_active
                or self._dictation_transcribing
            ):
                return {"ok": False, "error": "Уже идёт расшифровка или диктовка"}
        p = Path(file_path)
        if not p.exists() or not p.is_file():
            return {"ok": False, "error": "Файл не найден"}
        if p.suffix.lower() not in MEDIA_EXTENSIONS:
            return {
                "ok": False,
                "error": f"Неподдерживаемый формат: {p.suffix or 'без расширения'}",
            }
        return self._start_transcription_job(
            audio_path=p,
            title=p.stem,
            source_type="file",
            source_name=p.name,
            auto_copy=False,
            cleanup_temp_audio=False,
        )

    def cancel_transcription(self) -> dict[str, Any]:
        self._engine.cancel()
        return {"ok": True}

    # ------------------------------------------------------------------
    # Push-to-Type Dictation (F-01)
    # ------------------------------------------------------------------
    def _hud_theme_colors(self, settings: dict[str, Any]) -> tuple[str, str]:
        bg = get_theme_background_color(settings.get("theme"))
        accent_map = {
            "slate": "#64748b", "zinc": "#71717a", "red": "#ef4444", "orange": "#f97316",
            "amber": "#f59e0b", "lime": "#84cc16", "emerald": "#10b981", "teal": "#14b8a6",
            "cyan": "#06b6d4", "sky": "#0ea5e9", "blue": "#3b82f6", "indigo": "#6366f1",
            "violet": "#8b5cf6", "purple": "#a855f7", "fuchsia": "#d946ef", "rose": "#f43f5e",
        }
        accent = accent_map.get(str(settings.get("accent_color") or ""), "#3b82f6")
        return bg, accent

    def toggle_dictation(self) -> dict[str, Any]:
        with self._lock:
            if self._dictation_active:
                pass_to_finish = True
            else:
                pass_to_finish = False
        if pass_to_finish:
            return self._finish_dictation()

        cur_s = self._api.get_settings_snapshot()
        hud_pos = str(cur_s.get("dictation_hud_position") or "bottom")
        bg_hex, acc_hex = self._hud_theme_colors(cur_s)
        fg_hwnd = get_foreground_window()

        with self._lock:
            if self._transcribing or self._dictation_transcribing or self._stopping_rec or self._starting_rec:
                self._hud.show_status(
                    "Занято расшифровкой",
                    kind="warning",
                    duration_sec=1.4,
                    position=hud_pos,
                    bg_hex=bg_hex,
                    accent_hex=acc_hex,
                    target_hwnd=fg_hwnd,
                )
                return {"ok": False, "error": "Занято расшифровкой"}
            if self._recorder.get_status().get("recording"):
                self._hud.show_status(
                    "Идёт обычная запись",
                    kind="warning",
                    duration_sec=1.4,
                    position=hud_pos,
                    bg_hex=bg_hex,
                    accent_hex=acc_hex,
                    target_hwnd=fg_hwnd,
                )
                return {"ok": False, "error": "Идёт обычная запись"}
            self._starting_rec = True

        self._cancel_idle_unload_timer()
        mic_id = cur_s.get("mic_device")
        mic_name = str(cur_s.get("mic_device_name") or "")
        try:
            self._recorder.start(
                device=int(mic_id) if mic_id is not None else None,
                device_name=mic_name,
            )
            with self._lock:
                self._dictation_active = True
                self._dictation_hwnd = fg_hwnd
        except Exception as exc:
            if cur_s.get("dictation_sound_feedback", True):
                play_dictation_sound("error")
            self._hud.show_status(
                f"Ошибка микрофона: {exc}",
                kind="error",
                duration_sec=1.8,
                position=hud_pos,
                bg_hex=bg_hex,
                accent_hex=acc_hex,
                target_hwnd=fg_hwnd,
            )
            return {"ok": False, "error": str(exc)}
        finally:
            with self._lock:
                self._starting_rec = False

        if hasattr(self._api, "set_dictation_cancel_hotkey"):
            self._api.set_dictation_cancel_hotkey(True)
        if cur_s.get("dictation_sound_feedback", True):
            play_dictation_sound("start")
        self._hud.show_recording(
            position=hud_pos,
            bg_hex=bg_hex,
            accent_hex=acc_hex,
            get_status_fn=self._recorder.get_status,
            target_hwnd=fg_hwnd,
        )
        return {"ok": True, "recording": True}

    def cancel_dictation(self) -> dict[str, Any]:
        with self._lock:
            if not self._dictation_active:
                return {"ok": False}
            self._dictation_active = False
            self._dictation_hwnd = 0
        if hasattr(self._api, "set_dictation_cancel_hotkey"):
            self._api.set_dictation_cancel_hotkey(False)
        self._recorder.cancel()
        cur_s = self._api.get_settings_snapshot()
        if cur_s.get("dictation_sound_feedback", True):
            play_dictation_sound("cancel")
        self._hud.hide()
        return {"ok": True, "cancelled": True}

    def _finish_dictation(self) -> dict[str, Any]:
        with self._lock:
            if not self._dictation_active:
                return {"ok": False}
            self._dictation_active = False
            self._dictation_transcribing = True
            target_hwnd = self._dictation_hwnd
            self._dictation_hwnd = 0

        if hasattr(self._api, "set_dictation_cancel_hotkey"):
            self._api.set_dictation_cancel_hotkey(False)

        try:
            audio_16k, duration = self._recorder.stop_and_get_array()
        except Exception:
            with self._lock:
                self._dictation_transcribing = False
            self._hud.hide()
            return {"ok": False}

        if audio_16k.size < 2400 or duration < 0.15:
            with self._lock:
                self._dictation_transcribing = False
            self._hud.hide()
            return {"ok": True, "empty": True}

        cur_s = self._api.get_settings_snapshot()
        self._hud.show_transcribing("Распознавание...")

        def _worker() -> None:
            try:
                render_busy = bool(self._api.get_render_status().get("running"))
                use_device = "cpu" if render_busy else str(cur_s.get("device", "auto"))
                use_compute = "int8" if render_busy else str(cur_s.get("compute_type", "auto"))
                beam = min(5, max(1, int(cur_s.get("beam_size", 5) or 5)))

                result = self._engine.transcribe(
                    audio_16k,
                    model_name=str(cur_s.get("model", "large-v3-turbo")),
                    language=str(cur_s.get("language", "auto")),
                    device=use_device,
                    compute_type=use_compute,
                    beam_size=beam,
                    vad_filter=bool(cur_s.get("vad_filter", True)),
                    diarization_enabled=False,
                    initial_prompt=str(cur_s.get("initial_prompt") or ""),
                    hotwords=self.build_hotwords(cur_s),
                    clear_cancel=True,
                )

                final_text = self.clean_dictation_text(
                    result.get("text", ""),
                    cur_s.get("word_replacements") or [],
                    replacements_enabled=bool(cur_s.get("replacements_enabled", True)),
                    trailing_space=bool(cur_s.get("dictation_trailing_space", False)),
                )
                if not final_text:
                    self._hud.show_status("Речь не распознана", kind="warning", duration_sec=1.2)
                    return

                dict_words = len(final_text.strip().split())
                dict_dur = round(float(result.get("duration") or duration), 2)
                stats_svc = getattr(self._api, "_stats", None)
                if stats_svc is not None:
                    try:
                        stats_svc.record_dictation(
                            dict_words,
                            dict_dur,
                            language=str(result.get("language") or ""),
                        )
                    except Exception:
                        pass

                if cur_s.get("dictation_save_to_history", False):
                    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
                    dict_segments = copy.deepcopy(result.get("segments") or [])
                    if cur_s.get("replacements_enabled", True):
                        rules = cur_s.get("word_replacements") or []
                        if rules:
                            for seg in dict_segments:
                                if isinstance(seg, dict) and seg.get("text"):
                                    seg["text"] = self.apply_word_replacements(
                                        str(seg.get("text", "")), rules
                                    )
                    new_item: dict[str, Any] = {
                        "id": str(uuid.uuid4()),
                        "title": f"Диктовка {datetime.now().strftime('%d.%m %H:%M')}",
                        "text": final_text.strip(),
                        "segments": dict_segments,
                        "speakers": {},
                        "language": result.get("language") or "",
                        "duration": dict_dur,
                        "model": result.get("model") or str(cur_s.get("model", "")),
                        "device": result.get("device") or use_device,
                        "source_type": "dictation",
                        "source_name": "Диктовка",
                        "created_at": now_str,
                        "saved_path": None,
                    }
                    with self._lock:
                        self._history.insert(0, new_item)
                        save_history(self._history)
                        item_snap = copy.deepcopy(new_item)
                    self._api._emit(
                        "transcribe_done",
                        {"item": item_snap, "updated": False, "background": True},
                        target="main",
                    )
                    self._emit_stats_updated()

                paste_res = paste_text_to_active_window(
                    final_text,
                    target_hwnd=target_hwnd,
                    restore_clipboard=bool(cur_s.get("dictation_restore_clipboard", True)),
                )
                if cur_s.get("dictation_sound_feedback", True):
                    play_dictation_sound("done" if paste_res.get("ok") else "error")
                if paste_res.get("copied_only"):
                    self._hud.show_status("Скопировано в буфер", kind="warning", duration_sec=1.8)
                elif not paste_res.get("ok"):
                    self._hud.show_status(
                        str(paste_res.get("error") or "Ошибка вставки"),
                        kind="error",
                        duration_sec=1.8,
                    )
                else:
                    self._hud.hide()
            except Exception as exc:
                if cur_s.get("dictation_sound_feedback", True):
                    play_dictation_sound("error")
                self._hud.show_status(f"Ошибка: {exc}", kind="error", duration_sec=1.8)
            finally:
                with self._lock:
                    self._dictation_transcribing = False
                self._schedule_idle_unload()

        threading.Thread(target=_worker, daemon=True, name="MultiTool-DictationWorker").start()
        return {"ok": True}

    # ------------------------------------------------------------------
    # Synchronous External File Transcription (Telegram Pocket Whisper F-02)
    # ------------------------------------------------------------------
    def transcribe_external_file(
        self,
        audio_path: Path,
        *,
        title: str,
        source_type: str = "telegram",
        source_name: str = "",
        language: str | None = None,
        diarize: bool | None = None,
        force_device: str | None = None,
        save_to_history: bool = True,
        replace_item_id: str | None = None,
        on_status: Any = None,
        stop_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        """Transcribe an audio/video file synchronously for background callers (e.g. Telegram bot)."""
        p = Path(audio_path)
        if not p.is_file():
            return {"ok": False, "error": "Файл не найден"}

        # Wait briefly if another transcription or recording stop is active
        wait_deadline = time.monotonic() + 120.0
        while True:
            if stop_event is not None and stop_event.is_set():
                return {"ok": False, "error": "Операция отменена"}
            with self._lock:
                if (
                    not self._transcribing
                    and not self._starting_rec
                    and not self._stopping_rec
                    and not self._dictation_active
                    and not self._dictation_transcribing
                ):
                    if not self._recorder.get_status().get("recording"):
                        self._transcribing = True
                        break
            if time.monotonic() >= wait_deadline:
                return {"ok": False, "error": "Расшифровщик занят другой задачей"}
            if stop_event is not None:
                if stop_event.wait(0.25):
                    return {"ok": False, "error": "Операция отменена"}
            else:
                time.sleep(0.25)

        self._cancel_idle_unload_timer()
        self._engine.reset_cancel()
        s = self._api.get_settings_snapshot()
        try:
            use_lang = language if language in ("auto", "ru", "en") else str(s.get("language", "auto"))
            use_diarize = bool(diarize) if diarize is not None else bool(s.get("diarization_enabled", False))
            use_device = force_device if force_device in ("auto", "cuda", "cpu") else str(s.get("device", "auto"))
            use_compute = "int8" if use_device == "cpu" else str(s.get("compute_type", "auto"))

            result = self._engine.transcribe(
                p,
                model_name=str(s.get("model", "large-v3-turbo")),
                language=use_lang,
                device=use_device,
                compute_type=use_compute,
                beam_size=int(s.get("beam_size", 5)),
                vad_filter=bool(s.get("vad_filter", True)),
                diarization_enabled=use_diarize,
                diarization_speakers=int(s.get("diarization_speakers", 0) or 0),
                diarization_sensitivity=int(s.get("diarization_sensitivity", 50)),
                initial_prompt=str(s.get("initial_prompt") or ""),
                hotwords=self.build_hotwords(s),
                clear_cancel=False,
                on_status=on_status,
            )

            final_segments = result["segments"]
            final_speakers: dict[str, str] = dict(result.get("speakers") or {})
            if s.get("replacements_enabled", True):
                rules = s.get("word_replacements") or []
                if rules:
                    for seg in final_segments:
                        seg["text"] = self.apply_word_replacements(seg.get("text", ""), rules)
                    if final_speakers:
                        final_text = format_transcript_with_speakers(final_segments, final_speakers)
                    else:
                        final_text = self.apply_word_replacements(result["text"], rules)
                else:
                    final_text = result["text"]
            else:
                final_text = result["text"]

            now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
            item_snapshot: dict[str, Any] | None = None
            updated_existing = False

            if save_to_history and replace_item_id:
                with self._lock:
                    existing = next((i for i in self._history if i.get("id") == replace_item_id), None)
                    if existing is not None:
                        existing["text"] = final_text
                        existing["segments"] = final_segments
                        existing["speakers"] = final_speakers
                        existing["updated_at"] = now_str
                        self._sync_saved_file(existing)
                        save_history(self._history)
                        item_snapshot = copy.deepcopy(existing)
                        updated_existing = True

            if item_snapshot is None:
                new_item: dict[str, Any] = {
                    "id": str(uuid.uuid4()),
                    "title": title,
                    "text": final_text,
                    "segments": final_segments,
                    "speakers": final_speakers,
                    "language": result["language"],
                    "duration": result["duration"],
                    "model": result["model"],
                    "device": result["device"],
                    "source_type": source_type,
                    "source_name": source_name or p.name,
                    "created_at": now_str,
                    "saved_path": None,
                }
                if save_to_history:
                    if s.get("auto_save", False) and new_item["text"]:
                        use_ts = bool(s.get("save_timestamps", False))
                        saved = self._write_item_to_save_dir(
                            new_item,
                            str(s.get("auto_save_format", "txt")),
                            str(s.get("save_dir", "")),
                            include_timestamps=use_ts,
                        )
                        if saved:
                            new_item["saved_path"] = str(saved)
                            new_item["saved_include_timestamps"] = use_ts
                    with self._lock:
                        self._history.insert(0, new_item)
                        save_history(self._history)
                item_snapshot = copy.deepcopy(new_item)

            if not updated_existing:
                stats_svc = getattr(self._api, "_stats", None)
                if stats_svc is not None:
                    try:
                        ext_words = len(final_text.strip().split()) if final_text else 0
                        stats_svc.record_transcription(
                            source_type=source_type,
                            words=ext_words,
                            duration_sec=float(result.get("duration") or 0.0),
                            language=str(result.get("language") or ""),
                            count=1,
                        )
                    except Exception:
                        pass

            if save_to_history:
                self._api._emit(
                    "transcribe_done",
                    {"item": item_snapshot, "updated": updated_existing, "background": True},
                    target="main",
                )
                self._emit_stats_updated()

            return {
                "ok": True,
                "item": item_snapshot,
                "txt": build_export_content(item_snapshot, "txt", include_timestamps=False),
                "srt": build_export_content(item_snapshot, "srt", include_timestamps=False),
            }
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        finally:
            with self._lock:
                self._transcribing = False
            self._schedule_idle_unload()

    # ------------------------------------------------------------------
    # Transcription Worker
    # ------------------------------------------------------------------
    def _start_transcription_job(
        self,
        *,
        audio_path: Path,
        title: str,
        source_type: str,
        source_name: str,
        auto_copy: bool,
        append_to_id: str | None = None,
        cleanup_temp_audio: bool = False,
        from_stopping: bool = False,
    ) -> dict[str, Any]:
        self._cancel_idle_unload_timer()
        with self._lock:
            if (
                self._transcribing
                or self._dictation_active
                or self._dictation_transcribing
                or (self._stopping_rec and not from_stopping)
            ):
                return {"ok": False, "error": "Уже идёт расшифровка или диктовка"}
            self._transcribing = True
            if from_stopping:
                self._stopping_rec = False

        # Reset cancel synchronously before worker launch so an immediate cancel() is never lost
        self._engine.reset_cancel()
        settings_snapshot = self._api.get_settings_snapshot()

        def worker() -> None:
            try:
                self._api._emit(
                    "transcribe_start",
                    {
                        "title": title,
                        "source_type": source_type,
                        "source_name": source_name,
                        "append_to_id": append_to_id,
                    },
                    target="all",
                )

                result = self._engine.transcribe(
                    audio_path,
                    model_name=str(settings_snapshot.get("model", "large-v3-turbo")),
                    language=str(settings_snapshot.get("language", "auto")),
                    device=str(settings_snapshot.get("device", "auto")),
                    compute_type=str(settings_snapshot.get("compute_type", "auto")),
                    beam_size=int(settings_snapshot.get("beam_size", 5)),
                    vad_filter=bool(settings_snapshot.get("vad_filter", True)),
                    diarization_enabled=bool(settings_snapshot.get("diarization_enabled", True)),
                    diarization_speakers=int(settings_snapshot.get("diarization_speakers", 0) or 0),
                    diarization_sensitivity=int(settings_snapshot.get("diarization_sensitivity", 50)),
                    initial_prompt=str(settings_snapshot.get("initial_prompt") or ""),
                    hotwords=self.build_hotwords(settings_snapshot),
                    clear_cancel=False,
                    on_status=lambda msg: self._api._emit(
                        "transcribe_status", {"message": msg}
                    ),
                    on_progress=lambda pct, partial: self._api._emit(
                        "transcribe_progress",
                        {
                            "progress": round(pct, 3),
                            "partial_text": partial,
                            "append_to_id": append_to_id,
                        },
                    ),
                )

                final_segments = result["segments"]
                final_speakers: dict[str, str] = dict(result.get("speakers") or {})
                if settings_snapshot.get("replacements_enabled", True):
                    rules = settings_snapshot.get("word_replacements") or []
                    if rules:
                        for seg in final_segments:
                            seg["text"] = self.apply_word_replacements(
                                seg.get("text", ""), rules
                            )
                        if final_speakers:
                            final_text = format_transcript_with_speakers(
                                final_segments, final_speakers
                            )
                        else:
                            final_text = self.apply_word_replacements(
                                result["text"], rules
                            )
                    else:
                        final_text = result["text"]
                else:
                    final_text = result["text"]

                updated_existing = False
                item_snapshot: dict[str, Any] | None = None

                if append_to_id:
                    with self._lock:
                        existing = next(
                            (i for i in self._history if i.get("id") == append_to_id),
                            None,
                        )
                        if existing is not None:
                            merged_speakers = dict(existing.get("speakers") or {})
                            prev_had_labels = (
                                len(merged_speakers) >= 2
                                or has_custom_speaker_names(merged_speakers)
                            )
                            for spk_id, spk_name in final_speakers.items():
                                if spk_id not in merged_speakers:
                                    merged_speakers[spk_id] = spk_name
                            if merged_speakers:
                                existing["speakers"] = merged_speakers

                            offset = float(existing.get("duration") or 0.0)
                            shifted_segs = []
                            for s in final_segments:
                                shifted = {
                                    "start": round(float(s["start"]) + offset, 2),
                                    "end": round(float(s["end"]) + offset, 2),
                                    "text": s["text"],
                                }
                                if s.get("speaker"):
                                    shifted["speaker"] = s["speaker"]
                                shifted_segs.append(shifted)
                            existing["segments"] = (existing.get("segments") or []) + shifted_segs

                            now_needs_labels = (
                                len(merged_speakers) >= 2
                                or has_custom_speaker_names(merged_speakers)
                            )
                            prev_text = (existing.get("text") or "").rstrip()

                            # If previous monologue had no speaker prefix and new append introduced a 2nd speaker,
                            # prefix the previous monologue cleanly with speaker_1's label
                            if not prev_had_labels and now_needs_labels and prev_text:
                                first_spk = merged_speakers.get("speaker_1", "Человек 1")
                                prev_text = f"{first_spk}: {prev_text}"

                            append_text = (
                                format_transcript_with_speakers(
                                    shifted_segs,
                                    merged_speakers,
                                    force_labels=now_needs_labels,
                                )
                                if merged_speakers
                                else final_text
                            )
                            sep = "\n\n" if now_needs_labels else " "
                            if prev_text and append_text:
                                existing["text"] = f"{prev_text}{sep}{append_text}"
                            elif append_text:
                                existing["text"] = append_text

                            existing["duration"] = round(
                                offset + float(result["duration"] or 0.0), 2
                            )
                            existing["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M")
                            self._sync_saved_file(existing)
                            save_history(self._history)
                            item_snapshot = copy.deepcopy(existing)
                            updated_existing = True

                if item_snapshot is None:
                    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
                    new_item: dict[str, Any] = {
                        "id": str(uuid.uuid4()),
                        "title": title,
                        "text": final_text,
                        "segments": final_segments,
                        "speakers": final_speakers,
                        "language": result["language"],
                        "duration": result["duration"],
                        "model": result["model"],
                        "device": result["device"],
                        "source_type": source_type,
                        "source_name": source_name,
                        "created_at": now_str,
                        "saved_path": None,
                    }

                    if settings_snapshot.get("auto_save", False) and new_item["text"]:
                        use_ts = bool(settings_snapshot.get("save_timestamps", False))
                        saved = self._write_item_to_save_dir(
                            new_item,
                            str(settings_snapshot.get("auto_save_format", "txt")),
                            str(settings_snapshot.get("save_dir", "")),
                            include_timestamps=use_ts,
                        )
                        if saved:
                            new_item["saved_path"] = str(saved)
                            new_item["saved_include_timestamps"] = use_ts

                    with self._lock:
                        self._history.insert(0, new_item)
                        save_history(self._history)
                        item_snapshot = copy.deepcopy(new_item)

                stats_svc = getattr(self._api, "_stats", None)
                if stats_svc is not None:
                    try:
                        job_words = len(final_text.strip().split()) if final_text else 0
                        stats_svc.record_transcription(
                            source_type=source_type,
                            words=job_words,
                            duration_sec=float(result.get("duration") or 0.0),
                            language=str(result.get("language") or ""),
                            count=0 if updated_existing else 1,
                        )
                    except Exception:
                        pass

                if auto_copy and final_text:
                    self._api.copy_to_clipboard(final_text)

                self._api._emit(
                    "transcribe_done",
                    {"item": item_snapshot, "updated": updated_existing},
                    target="main",
                )
                self._emit_stats_updated()
            except Exception as exc:
                self._api._emit("transcribe_error", {"error": str(exc)}, target="all")
            finally:
                # Automatically remove temporary mic WAV after transcription finishes/cancels
                if cleanup_temp_audio:
                    try:
                        if audio_path.is_file():
                            audio_path.unlink(missing_ok=True)
                    except OSError:
                        pass
                with self._lock:
                    self._transcribing = False
                self._schedule_idle_unload()

        threading.Thread(target=worker, daemon=True, name="MultiTool-TranscribeWorker").start()
        return {"ok": True}

    # ------------------------------------------------------------------
    # CRUD & Export
    # ------------------------------------------------------------------
    def update_transcript(
        self, item_id: str, text: str | None = None, title: str | None = None
    ) -> dict[str, Any]:
        with self._lock:
            for item in self._history:
                if item.get("id") == item_id:
                    if text is not None:
                        item["text"] = text
                    if title is not None and title.strip():
                        item["title"] = title.strip()
                    item["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M")
                    save_history(self._history, fast_autosave=True)
                    self._sync_saved_file(item)
                    item_snapshot = copy.deepcopy(item)
                    break
            else:
                return {"ok": False, "error": "Запись не найдена"}
        self._emit_stats_updated()
        return {"ok": True, "item": item_snapshot}

    def apply_replacements_to_item(
        self, item_id: str, text_override: str | None = None
    ) -> dict[str, Any]:
        settings_snap = self._api.get_settings_snapshot()
        rules = settings_snap.get("word_replacements") or []
        if not rules:
            return {"ok": False, "error": "Нет правил автозамены"}

        with self._lock:
            item = next((i for i in self._history if i.get("id") == item_id), None)
            if item is None:
                return {"ok": False, "error": "Запись не найдена"}

            base_text = str(item.get("text") or "") if text_override is None else str(text_override)
            item["text"] = self.apply_word_replacements(base_text, rules)

            segs = item.get("segments")
            if isinstance(segs, list) and segs:
                new_segs: list[dict[str, Any]] = []
                for seg in segs:
                    if isinstance(seg, dict):
                        seg_copy = dict(seg)
                        seg_copy["text"] = self.apply_word_replacements(
                            str(seg_copy.get("text") or ""), rules
                        )
                        new_segs.append(seg_copy)
                item["segments"] = new_segs

            item["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M")
            save_history(self._history)
            self._sync_saved_file(item)
            item_snapshot = copy.deepcopy(item)

        self._emit_stats_updated()
        return {"ok": True, "item": item_snapshot}

    def rename_speaker(
        self, item_id: str, speaker_id: str, new_name: str
    ) -> dict[str, Any]:
        with self._lock:
            item = next((i for i in self._history if i.get("id") == item_id), None)
            if item is None:
                return {"ok": False, "error": "Запись не найдена"}

            speakers = item.get("speakers")
            if not isinstance(speakers, dict) or speaker_id not in speakers:
                return {"ok": False, "error": "Собеседник не найден"}

            cleaned = " ".join(str(new_name or "").split()).strip()[:60]
            if not cleaned:
                m = re.search(r"(\d+)$", speaker_id)
                cleaned = f"Человек {m.group(1)}" if m else "Человек 1"

            for other_id, other_name in speakers.items():
                if other_id != speaker_id and str(other_name).strip().lower() == cleaned.lower():
                    return {
                        "ok": False,
                        "error": f"Имя «{cleaned}» уже используется другим собеседником",
                    }

            old_name = str(speakers[speaker_id])
            if cleaned == old_name:
                return {"ok": True, "item": copy.deepcopy(item), "unchanged": True}

            speakers[speaker_id] = cleaned
            current_text = str(item.get("text") or "")

            # If single speaker was reset back to default label ("Человек 1"), strip redundant prefix
            is_single_default = len(speakers) == 1 and not has_custom_speaker_names(speakers)
            label_re = re.compile(rf"(?m)^{re.escape(old_name)}:(\s*)")
            if is_single_default and label_re.search(current_text):
                item["text"] = label_re.sub("", current_text)
            elif label_re.search(current_text):
                item["text"] = label_re.sub(lambda m: f"{cleaned}:{m.group(1)}", current_text)
            elif len(speakers) == 1 and current_text.strip() and not is_single_default:
                item["text"] = f"{cleaned}: {current_text.strip()}"
            elif item.get("segments"):
                item["text"] = format_transcript_with_speakers(
                    item["segments"], speakers, force_labels=not is_single_default
                )

            item["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M")
            save_history(self._history)
            self._sync_saved_file(item)
            item_snapshot = copy.deepcopy(item)

        self._emit_stats_updated()
        return {
            "ok": True,
            "item": item_snapshot,
            "old_name": old_name,
            "new_name": cleaned,
        }

    def delete_history_item(self, item_id: str) -> dict[str, Any]:
        with self._lock:
            before = len(self._history)
            self._history = [i for i in self._history if i.get("id") != item_id]
            changed = len(self._history) != before
            if changed:
                delete_history_item_segments(item_id)
                save_history(self._history)
        if changed:
            self._emit_stats_updated()
        return {"ok": True, "history": self.compact_history_list()}

    def clear_history(self) -> dict[str, Any]:
        if self._recorder.get_status().get("recording"):
            return {"ok": False, "error": "Сначала останови текущую запись"}
        with self._lock:
            if (
                self._transcribing
                or self._stopping_rec
                or self._dictation_active
                or self._dictation_transcribing
            ):
                return {"ok": False, "error": "Дождись окончания текущей расшифровки"}
            removed = len(self._history)
            item_ids = [str(i.get("id") or "") for i in self._history if isinstance(i, dict)]
            self._history = []
            for item_id in item_ids:
                if item_id:
                    delete_history_item_segments(item_id)
            if removed > 0:
                save_history(self._history)
        if removed > 0:
            self._emit_stats_updated()
        return {"ok": True, "removed": removed, "history": []}

    def save_to_default_folder(
        self,
        item_id: str,
        fmt: str = "txt",
        include_timestamps: bool | None = None,
    ) -> dict[str, Any]:
        cur_s = self._api.get_settings_snapshot()
        save_dir_str = str(cur_s.get("save_dir", ""))
        default_ts = bool(cur_s.get("save_timestamps", False))
        with self._lock:
            item = next((i for i in self._history if i.get("id") == item_id), None)
            if item is None:
                return {"ok": False, "error": "Запись не найдена"}
            item_copy = copy.deepcopy(item)

        use_ts = default_ts if include_timestamps is None else bool(include_timestamps)
        out = self._write_item_to_save_dir(
            item_copy, fmt, save_dir_str, include_timestamps=use_ts
        )
        if not out:
            return {"ok": False, "error": "Не удалось сохранить файл"}

        with self._lock:
            live_item = next((i for i in self._history if i.get("id") == item_id), None)
            if live_item is not None:
                live_item["saved_path"] = str(out)
                live_item["saved_include_timestamps"] = use_ts
                save_history(self._history)
                item_copy = copy.deepcopy(live_item)
        return {"ok": True, "path": str(out), "item": item_copy}

    def export_transcript_to_path(
        self,
        item_id: str,
        out_path: Path,
        fmt: str,
        include_timestamps: bool,
    ) -> dict[str, Any]:
        with self._lock:
            item = next((i for i in self._history if i.get("id") == item_id), None)
            if item is None:
                return {"ok": False, "error": "Запись не найдена"}
            item_copy = copy.deepcopy(item)
        try:
            content = build_export_content(item_copy, fmt, include_timestamps=include_timestamps)
            write_text_atomic(out_path, content)
            return {"ok": True, "path": str(out_path)}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
