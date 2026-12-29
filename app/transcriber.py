from __future__ import annotations

import gc
import os
import sys
import threading
import time
import wave
from pathlib import Path
from typing import Any, Callable

import numpy as np

from .config import format_transcript_with_speakers
from .diarizer import SpeakerDiarizer, split_segment_by_words


def decode_audio_16k(audio_path: str | Path) -> np.ndarray:
    """Decode any audio/video file to 16kHz mono float32 without relying on PyAV's removed metadata_errors arg."""
    path = Path(audio_path)

    # Fast path for our own 16kHz mono 16-bit PCM recordings
    if path.suffix.lower() == ".wav":
        try:
            with wave.open(str(path), "rb") as wf:
                if (
                    wf.getnchannels() == 1
                    and wf.getsampwidth() == 2
                    and wf.getframerate() == 16000
                ):
                    raw = wf.readframes(wf.getnframes())
                    return np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
        except Exception:
            pass

    # Universal path via PyAV (supports mp3, wav, ogg, flac, m4a, mp4, mkv, webm, etc.)
    import av

    resampler = av.audio.resampler.AudioResampler(
        format="s16", layout="mono", rate=16000
    )
    chunks: list[np.ndarray] = []

    with av.open(str(path)) as container:
        audio_streams = [s for s in container.streams if s.type == "audio"]
        if not audio_streams:
            raise RuntimeError("В файле не найдена аудиодорожка")
        stream = audio_streams[0]
        for frame in container.decode(stream):
            resampled = resampler.resample(frame)
            if not isinstance(resampled, list):
                resampled = [resampled]
            for rf in resampled:
                arr = rf.to_ndarray()
                chunks.append(arr.reshape(-1))

        # Flush resampler
        flushed = resampler.resample(None)
        if flushed:
            if not isinstance(flushed, list):
                flushed = [flushed]
            for rf in flushed:
                arr = rf.to_ndarray()
                chunks.append(arr.reshape(-1))

    if not chunks:
        return np.zeros(0, dtype=np.float32)

    pcm16 = np.concatenate(chunks)
    return pcm16.astype(np.float32) / 32768.0


def preprocess_audio_for_asr(audio_16k: np.ndarray, sample_rate: int = 16000) -> np.ndarray:
    """Clean 16kHz speech audio: remove DC offset, sub-70Hz rumble, and gently boost quiet voices."""
    if audio_16k.size == 0:
        return audio_16k.astype(np.float32, copy=False)

    sig = audio_16k.astype(np.float32, copy=True)
    # 1. Remove DC offset
    sig -= float(sig.mean())

    # 2. Constant-memory overlap-add zero-phase high-pass filter (55..80 Hz taper)
    # Avoids multi-GB full-signal FFT spikes on long recordings
    n = sig.size
    if n >= 512:
        win_len = 65536 if n >= 65536 else (1 << (n - 1).bit_length())
        win_len = max(512, min(65536, win_len))
        freqs = np.fft.rfftfreq(win_len, d=1.0 / sample_rate)
        gain = np.ones(freqs.size, dtype=np.float32)
        gain[freqs <= 55.0] = 0.0
        trans = (freqs > 55.0) & (freqs < 80.0)
        if np.any(trans):
            t = (freqs[trans] - 55.0) / 25.0
            gain[trans] = (0.5 - 0.5 * np.cos(np.pi * t)).astype(np.float32)

        if n <= win_len:
            padded = np.zeros(win_len, dtype=np.float32)
            padded[:n] = sig
            spec = np.fft.rfft(padded)
            spec *= gain
            sig = np.fft.irfft(spec, n=win_len)[:n].astype(np.float32, copy=False)
        else:
            hop = win_len // 2
            window = np.hanning(win_len).astype(np.float32)
            # Reflect-pad by one hop on both sides so Hann overlap-add sum stays 1.0 at edges
            padded_sig = np.pad(sig, (hop, hop), mode="reflect")
            pn = padded_sig.size
            out = np.zeros(pn, dtype=np.float32)
            norm = np.zeros(pn, dtype=np.float32)
            pos = 0
            while pos < pn:
                end = min(pos + win_len, pn)
                chunk = np.zeros(win_len, dtype=np.float32)
                chunk[: end - pos] = padded_sig[pos:end]
                chunk *= window
                spec = np.fft.rfft(chunk)
                spec *= gain
                filt = np.fft.irfft(spec, n=win_len).astype(np.float32, copy=False)
                out[pos:end] += filt[: end - pos]
                norm[pos:end] += window[: end - pos]
                pos += hop
            np.divide(out, np.maximum(norm, 1e-4), out=out)
            sig = out[hop : hop + n].copy()

    # 3. Adaptive speech loudness normalization (boost quiet microphones without amplifying silence)
    win = 320  # 20 ms
    num_frames = sig.size // win
    if num_frames >= 5:
        blocks = sig[: num_frames * win].reshape(num_frames, win)
        frame_rms = np.sqrt(np.mean(blocks * blocks, axis=1))
        speech_level = float(np.percentile(frame_rms, 95))
    else:
        speech_level = float(np.sqrt(np.mean(sig * sig)))

    if 0.0015 < speech_level < 0.08:
        target_gain = min(10.0, 0.08 / speech_level)
        peak = float(np.max(np.abs(sig)))
        if peak > 1e-6:
            max_no_clip_gain = 0.95 / peak
            target_gain = min(target_gain, max_no_clip_gain)
        if target_gain > 1.05:
            sig *= target_gain

    return np.clip(sig, -1.0, 1.0)


def register_cuda_dlls() -> None:
    """Expose pip-installed NVIDIA CUDA 12 / cuDNN DLLs on Windows (for CTranslate2 and ONNX Runtime)."""
    if os.name != "nt":
        return

    candidates: list[Path] = []
    seen: set[str] = set()

    def _collect_nvidia_bins(site_root: Path) -> None:
        nv_root = site_root / "nvidia"
        if not nv_root.is_dir():
            return
        try:
            for sub in nv_root.iterdir():
                bin_dir = sub / "bin"
                if bin_dir.is_dir():
                    key = str(bin_dir.resolve()).lower()
                    if key not in seen:
                        seen.add(key)
                        candidates.append(bin_dir)
        except OSError:
            pass

    for base in sys.path:
        if not base:
            continue
        _collect_nvidia_bins(Path(base))

    # Also check .venv directly relative to sys.prefix and executable
    for root_dir in (Path(sys.prefix), Path(sys.executable).resolve().parent.parent):
        _collect_nvidia_bins(root_dir / "Lib" / "site-packages")

    # Register DLL directories for this process only (do not pollute PATH for child blender.exe)
    for d in candidates:
        try:
            os.add_dll_directory(str(d))
        except Exception:
            pass


AVAILABLE_MODELS = [
    {
        "id": "large-v3-turbo",
        "label": "Large v3 Turbo",
        "desc": "Баланс скорости и точности (~1.6 ГБ)",
    },
    {
        "id": "large-v3",
        "label": "Large v3",
        "desc": "Максимальная точность (~3.1 ГБ)",
    },
    {
        "id": "medium",
        "label": "Medium",
        "desc": "Средняя (~1.5 ГБ)",
    },
    {
        "id": "small",
        "label": "Small",
        "desc": "Быстрая (~480 МБ)",
    },
    {
        "id": "base",
        "label": "Base",
        "desc": "Минимальная (~145 МБ)",
    },
]


class WhisperEngine:
    _CUDA_COOLDOWN_SEC = 120.0

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._infer_lock = threading.Lock()
        self._model: Any = None
        self._loaded_key: tuple[str, str, str] | None = None
        self._requested_key: tuple[str, str, str] | None = None
        self._cuda_failed = False
        self._cuda_failed_at = 0.0
        self._cuda_failed_model = ""
        self._cancel_event = threading.Event()
        self._diarizer = SpeakerDiarizer()

    @staticmethod
    def _release_model_instance(model: Any) -> None:
        if model is None:
            return
        try:
            inner = getattr(model, "model", None)
            if inner is not None and hasattr(inner, "unload_model"):
                inner.unload_model()
        except Exception:
            pass

    def unload(self) -> bool:
        """Unload Whisper model from VRAM/RAM (blocks until any active inference finishes)."""
        with self._infer_lock:
            with self._lock:
                model = self._model
                self._model = None
                self._loaded_key = None
                self._requested_key = None
        if model is not None:
            self._release_model_instance(model)
            del model
            gc.collect()
            return True
        return False

    def unload_if_idle(self) -> bool:
        """Unload Whisper model only if no inference is currently running."""
        if not self._infer_lock.acquire(blocking=False):
            return False
        try:
            with self._lock:
                model = self._model
                self._model = None
                self._loaded_key = None
                self._requested_key = None
        finally:
            self._infer_lock.release()
        if model is not None:
            self._release_model_instance(model)
            del model
            gc.collect()
            return True
        return False

    def _is_cuda_in_cooldown(self, model_name: str) -> bool:
        if not self._cuda_failed:
            return False
        if (
            model_name != self._cuda_failed_model
            or (time.monotonic() - self._cuda_failed_at) >= self._CUDA_COOLDOWN_SEC
        ):
            self._cuda_failed = False
            self._cuda_failed_at = 0.0
            self._cuda_failed_model = ""
            return False
        return True

    def _mark_cuda_failed(self, model_name: str) -> None:
        self._cuda_failed = True
        self._cuda_failed_at = time.monotonic()
        self._cuda_failed_model = model_name

    @staticmethod
    def detect_hardware() -> dict[str, Any]:
        cuda_count = 0
        try:
            import ctranslate2

            cuda_count = ctranslate2.get_cuda_device_count()
        except Exception:
            cuda_count = 0
        return {
            "cuda_available": cuda_count > 0,
            "cuda_devices": cuda_count,
            "recommended_device": "cuda" if cuda_count > 0 else "cpu",
        }

    @staticmethod
    def _is_cuda_runtime_error(exc: Exception) -> bool:
        msg = str(exc or "").lower()
        if any(
            kw in msg
            for kw in (
                "cuda",
                "cublas",
                "cudnn",
                "out of memory",
                "oom",
                "gpu",
                "device",
                "ctranslate2",
                "dll",
                "library",
                "alloc",
                "driver",
            )
        ):
            return True
        return isinstance(exc, (RuntimeError, OSError))

    def _resolve_device_and_compute(
        self, device: str, compute_type: str, model_name: str = ""
    ) -> tuple[str, str]:
        hw = self.detect_hardware()
        resolved_device = device
        if resolved_device == "auto":
            resolved_device = (
                "cuda"
                if (hw["cuda_available"] and not self._is_cuda_in_cooldown(model_name))
                else "cpu"
            )
        elif resolved_device == "cuda":
            if not hw["cuda_available"] or self._is_cuda_in_cooldown(model_name):
                resolved_device = "cpu"

        resolved_compute = compute_type
        if resolved_compute == "auto":
            resolved_compute = "float16" if resolved_device == "cuda" else "int8"
        elif resolved_device == "cpu" and resolved_compute == "float16":
            resolved_compute = "int8"

        return resolved_device, resolved_compute

    def _ensure_model(
        self,
        model_name: str,
        device: str,
        compute_type: str,
        on_status: Callable[[str], None] | None = None,
    ) -> tuple[Any, str, str]:
        req_key = (model_name, device, compute_type)
        resolved_device, resolved_compute = self._resolve_device_and_compute(
            device, compute_type, model_name
        )
        key = (model_name, resolved_device, resolved_compute)
        with self._lock:
            if self._model is not None and self._loaded_key == key:
                assert self._loaded_key is not None
                return self._model, self._loaded_key[1], self._loaded_key[2]

            # Release old model before allocating new one to avoid doubling VRAM/RAM usage
            if self._model is not None:
                old_model = self._model
                self._model = None
                self._loaded_key = None
                self._requested_key = None
                self._release_model_instance(old_model)
                del old_model
                gc.collect()

            if on_status:
                on_status(
                    f"Загрузка модели {model_name} ({resolved_device.upper()}, {resolved_compute})..."
                )

            from faster_whisper import WhisperModel

            try:
                model = WhisperModel(
                    model_name,
                    device=resolved_device,
                    compute_type=resolved_compute,
                )
            except Exception as exc:
                if resolved_device == "cuda":
                    self._mark_cuda_failed(model_name)
                    if on_status:
                        on_status(f"CUDA недоступна ({exc}), переключаюсь на CPU...")
                    resolved_device = "cpu"
                    resolved_compute = "int8"
                    key = (model_name, resolved_device, resolved_compute)
                    model = WhisperModel(
                        model_name,
                        device=resolved_device,
                        compute_type=resolved_compute,
                    )
                else:
                    raise

            self._model = model
            self._loaded_key = key
            self._requested_key = req_key
            return self._model, resolved_device, resolved_compute

    def reset_cancel(self) -> None:
        self._cancel_event.clear()

    def cancel(self) -> None:
        self._cancel_event.set()

    def transcribe(
        self,
        audio_path: str | Path | np.ndarray,
        *,
        model_name: str = "large-v3-turbo",
        language: str = "auto",
        device: str = "auto",
        compute_type: str = "auto",
        beam_size: int = 5,
        vad_filter: bool = True,
        diarization_enabled: bool = False,
        diarization_speakers: int = 0,
        diarization_sensitivity: int = 50,
        initial_prompt: str = "",
        hotwords: str = "",
        clear_cancel: bool = True,
        on_status: Callable[[str], None] | None = None,
        on_progress: Callable[[float, str], None] | None = None,
    ) -> dict[str, Any]:
        if clear_cancel:
            self._cancel_event.clear()
        if self._cancel_event.is_set():
            raise RuntimeError("Расшифровка отменена")

        if isinstance(audio_path, np.ndarray):
            raw_audio = audio_path.astype(np.float32, copy=False).reshape(-1)
        else:
            if on_status:
                on_status("Декодирование аудио...")
            raw_audio = decode_audio_16k(audio_path)
        if self._cancel_event.is_set():
            raise RuntimeError("Расшифровка отменена")
        if raw_audio.size == 0:
            raise RuntimeError("Аудиодорожка пуста")

        audio_array = preprocess_audio_for_asr(raw_audio)

        lang_arg = None if not language or language == "auto" else language
        prompt_arg = initial_prompt.strip() or None
        hotwords_arg = hotwords.strip() or None
        need_word_ts = bool(diarization_enabled and int(diarization_speakers or 0) != 1)
        vad_params = {
            "threshold": 0.35,
            "neg_threshold": 0.25,
            "min_speech_duration_ms": 180,
            "min_silence_duration_ms": 700,
            "speech_pad_ms": 400,
        }

        def _run_inference(active_model: Any) -> tuple[list[dict[str, Any]], list[str], float, str, float]:
            transcribe_kwargs: dict[str, Any] = {
                "language": lang_arg,
                "beam_size": max(1, min(10, int(beam_size))),
                "patience": 1.2,
                "repetition_penalty": 1.05,
                "compression_ratio_threshold": 2.2,
                "language_detection_segments": 3,
                "vad_filter": bool(vad_filter),
                "vad_parameters": vad_params,
                "word_timestamps": need_word_ts,
            }
            if need_word_ts:
                transcribe_kwargs["hallucination_silence_threshold"] = 1.5
            if prompt_arg:
                transcribe_kwargs["initial_prompt"] = prompt_arg
            if hotwords_arg:
                transcribe_kwargs["hotwords"] = hotwords_arg

            segments_iter, info = active_model.transcribe(audio_array, **transcribe_kwargs)

            total_dur = float(getattr(info, "duration", 0.0) or 0.0)
            det_lang = str(getattr(info, "language", "") or "")
            l_prob = float(getattr(info, "language_probability", 0.0) or 0.0)

            segs: list[dict[str, Any]] = []
            parts: list[str] = []

            for seg in segments_iter:
                if self._cancel_event.is_set():
                    raise RuntimeError("Расшифровка отменена")
                seg_text = (seg.text or "").strip()
                if not seg_text:
                    continue
                if need_word_ts:
                    sub_segs = split_segment_by_words(
                        seg.start, seg.end, seg_text, getattr(seg, "words", None)
                    )
                    segs.extend(sub_segs)
                    parts.extend(s["text"] for s in sub_segs)
                else:
                    segs.append(
                        {
                            "start": round(float(seg.start), 2),
                            "end": round(float(seg.end), 2),
                            "text": seg_text,
                        }
                    )
                    parts.append(seg_text)
                if on_progress:
                    pct = (
                        min(0.95 if need_word_ts else 0.99, float(seg.end) / total_dur)
                        if total_dur > 0
                        else 0.5
                    )
                    on_progress(pct, " ".join(parts))

            return segs, parts, total_dur, det_lang, l_prob

        with self._infer_lock:
            model, used_device, used_compute = self._ensure_model(
                model_name, device, compute_type, on_status=on_status
            )
            if self._cancel_event.is_set():
                raise RuntimeError("Расшифровка отменена")
            if on_status:
                on_status("Расшифровка аудио...")
            try:
                segments, text_parts, total_duration, detected_lang, lang_prob = _run_inference(model)
            except Exception as exc:
                if self._cancel_event.is_set():
                    raise
                if used_device == "cuda":
                    self._mark_cuda_failed(model_name)
                    model = None
                    if on_status:
                        on_status(f"Ошибка CUDA ({exc}), переключаюсь на CPU...")
                    model, used_device, used_compute = self._ensure_model(
                        model_name, "cpu", "int8", on_status=on_status
                    )
                    segments, text_parts, total_duration, detected_lang, lang_prob = _run_inference(model)
                else:
                    raise

        if self._cancel_event.is_set():
            raise RuntimeError("Расшифровка отменена")

        speakers: dict[str, str] = {}
        if diarization_enabled and segments:
            segments, speakers = self._diarizer.diarize(
                audio_array,
                segments,
                num_speakers=int(diarization_speakers or 0),
                sensitivity=int(diarization_sensitivity),
                on_status=on_status,
                cancel_event=self._cancel_event,
            )
            full_text = format_transcript_with_speakers(segments, speakers)
        else:
            full_text = " ".join(text_parts).strip()

        return {
            "text": full_text,
            "segments": segments,
            "speakers": speakers,
            "language": detected_lang,
            "language_probability": round(lang_prob, 3),
            "duration": round(total_duration, 2),
            "model": model_name,
            "device": used_device,
            "compute_type": used_compute,
        }

    def transcribe_live_chunk(
        self,
        audio_array: np.ndarray,
        *,
        model_name: str = "large-v3-turbo",
        language: str = "auto",
        device: str = "auto",
        compute_type: str = "auto",
        vad_filter: bool = True,
        initial_prompt: str = "",
        hotwords: str = "",
        stop_event: threading.Event | None = None,
        on_status: Callable[[str], None] | None = None,
    ) -> str:
        """Fast non-blocking preview transcription during active microphone recording."""
        if audio_array.size < 8000:  # < 0.5s
            return ""
        # Skip if final transcription is currently holding the inference lock
        if not self._infer_lock.acquire(blocking=False):
            return ""
        try:
            model, used_device, _ = self._ensure_model(
                model_name, device, compute_type, on_status=on_status
            )
            if stop_event is not None and stop_event.is_set():
                return ""
            cleaned = preprocess_audio_for_asr(audio_array)
            lang_arg = None if not language or language == "auto" else language
            live_kwargs: dict[str, Any] = {
                "language": lang_arg,
                "beam_size": 1,
                "vad_filter": bool(vad_filter),
                "vad_parameters": {
                    "threshold": 0.35,
                    "neg_threshold": 0.25,
                    "min_speech_duration_ms": 150,
                    "min_silence_duration_ms": 500,
                    "speech_pad_ms": 300,
                },
                "condition_on_previous_text": False,
            }
            if initial_prompt.strip():
                live_kwargs["initial_prompt"] = initial_prompt.strip()
            if hotwords.strip():
                live_kwargs["hotwords"] = hotwords.strip()

            def _run_live(active_model: Any) -> str:
                segments_iter, _ = active_model.transcribe(cleaned, **live_kwargs)
                parts = []
                for seg in segments_iter:
                    if stop_event is not None and stop_event.is_set():
                        return ""
                    t = (seg.text or "").strip()
                    if t:
                        parts.append(t)
                return " ".join(parts).strip()

            try:
                return _run_live(model)
            except Exception as exc:
                if stop_event is not None and stop_event.is_set():
                    return ""
                if used_device == "cuda" and self._is_cuda_runtime_error(exc):
                    self._mark_cuda_failed(model_name)
                    model = None
                    model, _, _ = self._ensure_model(model_name, "cpu", "int8", on_status=on_status)
                    if stop_event is not None and stop_event.is_set():
                        return ""
                    return _run_live(model)
                raise
        finally:
            self._infer_lock.release()
