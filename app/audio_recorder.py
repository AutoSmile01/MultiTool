from __future__ import annotations

import threading
import time
import wave
from collections import deque
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np
import sounddevice as sd

from .config import RECORDINGS_DIR, ensure_directories

SAMPLE_RATE = 16000
CHANNELS = 1
LEVEL_HISTORY_SIZE = 56


class AudioRecorder:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._lifecycle_lock = threading.Lock()
        self._stream: sd.InputStream | None = None
        self._chunks: list[np.ndarray] = []
        self._levels: deque[float] = deque([0.0] * LEVEL_HISTORY_SIZE, maxlen=LEVEL_HISTORY_SIZE)
        self._recording = False
        self._paused = False
        self._started_at = 0.0
        self._elapsed_before_pause = 0.0
        self._current_rms = 0.0
        self._stream_rate = SAMPLE_RATE

    @staticmethod
    def list_input_devices() -> list[dict[str, Any]]:
        devices: list[dict[str, Any]] = []
        try:
            default_in = sd.default.device[0]
        except Exception:
            default_in = None

        seen_names: set[str] = set()
        try:
            hostapis = sd.query_hostapis()
            # Prefer WASAPI or DirectSound on Windows to avoid duplicate MME/WDM entries
            preferred_apis = []
            for idx, api in enumerate(hostapis):
                name = str(api.get("name", "")).lower()
                if "wasapi" in name:
                    preferred_apis.insert(0, idx)
                elif "directsound" in name or "mme" in name:
                    preferred_apis.append(idx)

            all_devs = sd.query_devices()
            for api_idx in preferred_apis or range(len(hostapis)):
                api_default_in = hostapis[api_idx].get("default_input_device")
                for idx, dev in enumerate(all_devs):
                    if dev.get("max_input_channels", 0) <= 0:
                        continue
                    if preferred_apis and dev.get("hostapi") != api_idx:
                        continue
                    name = str(dev.get("name", f"Device {idx}")).strip()
                    key = name.lower()
                    if key in seen_names or (len(key) >= 28 and any(s.startswith(key) for s in seen_names)):
                        continue
                    seen_names.add(key)
                    devices.append(
                        {
                            "id": idx,
                            "name": name,
                            "is_default": idx == api_default_in or (api_default_in is None and idx == default_in),
                        }
                    )
        except Exception:
            pass
        return devices

    @staticmethod
    def _to_16k(audio: np.ndarray, src_rate: int) -> np.ndarray:
        if audio.size == 0 or src_rate == SAMPLE_RATE:
            return np.clip(audio, -1.0, 1.0)
        import av

        frame = av.AudioFrame.from_ndarray(
            audio.astype(np.float32, copy=False).reshape(1, -1),
            format="flt",
            layout="mono",
        )
        frame.sample_rate = src_rate
        resampler = av.audio.resampler.AudioResampler(
            format="flt", layout="mono", rate=SAMPLE_RATE
        )
        out_chunks: list[np.ndarray] = []
        for rf in resampler.resample(frame):
            out_chunks.append(rf.to_ndarray().reshape(-1))
        for rf in resampler.resample(None):
            out_chunks.append(rf.to_ndarray().reshape(-1))
        if not out_chunks:
            return np.zeros(0, dtype=np.float32)
        resampled = np.concatenate(out_chunks).astype(np.float32, copy=False)
        return np.clip(resampled, -1.0, 1.0)

    def _callback(self, indata: np.ndarray, frames: int, time_info: Any, status: Any) -> None:
        if self._paused or not self._recording:
            return
        if indata.ndim == 2 and indata.shape[1] > 1:
            mono = indata.mean(axis=1).astype(np.float32)
        else:
            mono = indata[:, 0].copy() if indata.ndim == 2 else indata.copy()
        rms = float(np.sqrt(np.mean(mono * mono))) if mono.size > 0 else 0.0
        # Gentle perceptual scaling for waveform visualization
        scaled = min(1.0, (rms * 7.5) ** 0.72)
        with self._lock:
            if self._paused or not self._recording:
                return
            self._chunks.append(mono)
            self._current_rms = scaled
            self._levels.append(scaled)

    @classmethod
    def resolve_device(cls, device: int | None, device_name: str = "") -> int | None:
        """Resolve saved device index, falling back to matching by name if USB device indices shifted."""
        if device is None and not device_name:
            return None
        if device is not None:
            try:
                info = sd.query_devices(device)
                if info.get("max_input_channels", 0) > 0:
                    if not device_name or str(info.get("name", "")).strip().lower() == device_name.strip().lower():
                        return device
            except Exception:
                pass
        if device_name:
            target = device_name.strip().lower()
            for d in cls.list_input_devices():
                if d["name"].lower() == target:
                    return int(d["id"])
            # Saved microphone is disconnected; fall back to system default instead of stale index
            return None
        return device

    def start(self, device: int | None = None, device_name: str = "") -> None:
        with self._lifecycle_lock:
            resolved_device = self.resolve_device(device, device_name)
            if resolved_device is not None:
                try:
                    dev_check = sd.query_devices(resolved_device)
                except Exception:
                    raise RuntimeError("Выбранный микрофон недоступен. Выбери другой в настройках.")
                if dev_check.get("max_input_channels", 0) <= 0:
                    raise RuntimeError("Выбранное устройство не поддерживает запись. Выбери другой микрофон.")

            with self._lock:
                if self._recording:
                    return
                self._chunks = []
                self._levels = deque([0.0] * LEVEL_HISTORY_SIZE, maxlen=LEVEL_HISTORY_SIZE)
                self._current_rms = 0.0
                self._paused = False
                self._elapsed_before_pause = 0.0
                self._started_at = time.monotonic()
                self._recording = True
                self._stream_rate = SAMPLE_RATE

            stream: sd.InputStream | None = None
            try:
                try:
                    stream = sd.InputStream(
                        samplerate=SAMPLE_RATE,
                        channels=CHANNELS,
                        dtype="float32",
                        device=resolved_device,
                        blocksize=800,  # ~50ms chunks -> smooth 20 FPS waveform
                        callback=self._callback,
                    )
                    stream.start()
                    cancelled = False
                    with self._lock:
                        if not self._recording:
                            cancelled = True
                        else:
                            self._stream_rate = SAMPLE_RATE
                            self._stream = stream
                    if cancelled:
                        try:
                            stream.stop()
                        except Exception:
                            pass
                        try:
                            stream.close()
                        except Exception:
                            pass
                        return
                except sd.PortAudioError:
                    if stream is not None:
                        try:
                            stream.close()
                        except Exception:
                            pass
                        stream = None
                    with self._lock:
                        if not self._recording:
                            return
                    target_dev = resolved_device
                    if target_dev is None:
                        target_dev = sd.default.device[0]
                    dev_info = sd.query_devices(target_dev, "input")
                    native_rate = max(8000, int(round(float(dev_info.get("default_samplerate") or 48000))))
                    max_ch = max(1, int(dev_info.get("max_input_channels") or 1))
                    last_exc: Exception | None = None
                    for ch in (1, min(2, max_ch)):
                        with self._lock:
                            if not self._recording:
                                return
                        try:
                            stream = sd.InputStream(
                                samplerate=native_rate,
                                channels=ch,
                                dtype="float32",
                                device=resolved_device,
                                blocksize=max(256, int(native_rate * 0.05)),
                                callback=self._callback,
                            )
                            stream.start()
                            cancelled = False
                            with self._lock:
                                if not self._recording:
                                    cancelled = True
                                else:
                                    self._stream_rate = native_rate
                                    self._stream = stream
                            if cancelled:
                                try:
                                    stream.stop()
                                except Exception:
                                    pass
                                try:
                                    stream.close()
                                except Exception:
                                    pass
                                return
                            last_exc = None
                            break
                        except sd.PortAudioError as exc:
                            last_exc = exc
                            if stream is not None:
                                try:
                                    stream.close()
                                except Exception:
                                    pass
                                stream = None
                    if last_exc is not None:
                        raise last_exc
            except Exception:
                if stream is not None:
                    try:
                        stream.stop()
                        stream.close()
                    except Exception:
                        pass
                with self._lock:
                    self._recording = False
                    self._stream = None
                raise

    def pause(self) -> bool:
        with self._lock:
            if not self._recording:
                return False
            if not self._paused:
                self._elapsed_before_pause += time.monotonic() - self._started_at
                self._paused = True
                self._current_rms = 0.0
            else:
                self._started_at = time.monotonic()
                self._paused = False
            return self._paused

    def cancel(self) -> None:
        with self._lifecycle_lock:
            stream = None
            with self._lock:
                self._recording = False
                self._paused = False
                self._chunks = []
                self._current_rms = 0.0
                stream = self._stream
                self._stream = None
            if stream is not None:
                try:
                    stream.stop()
                    stream.close()
                except Exception:
                    pass

    def stop_and_save(self) -> tuple[Path, float]:
        with self._lifecycle_lock:
            stream = None
            with self._lock:
                if not self._recording:
                    raise RuntimeError("Запись не запущена")
                duration = self._elapsed_before_pause
                if not self._paused:
                    duration += time.monotonic() - self._started_at
                self._recording = False
                self._paused = False
                chunks = list(self._chunks)
                stream_rate = self._stream_rate
                self._chunks = []
                self._current_rms = 0.0
                stream = self._stream
                self._stream = None

            if stream is not None:
                try:
                    stream.stop()
                    stream.close()
                except Exception:
                    pass

        if not chunks:
            raise RuntimeError("Аудио не записано. Проверь выбранный микрофон.")

        audio = self._to_16k(np.concatenate(chunks, axis=0), stream_rate)
        pcm16 = (audio * 32767.0).astype(np.int16)

        ensure_directories()
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        wav_path = RECORDINGS_DIR / f"rec_{stamp}.wav"
        suffix = 1
        while wav_path.exists():
            wav_path = RECORDINGS_DIR / f"rec_{stamp}_{suffix}.wav"
            suffix += 1
        with wave.open(str(wav_path), "wb") as wf:
            wf.setnchannels(CHANNELS)
            wf.setsampwidth(2)
            wf.setframerate(SAMPLE_RATE)
            wf.writeframes(pcm16.tobytes())

        actual_duration = float(len(audio)) / SAMPLE_RATE
        return wav_path, max(actual_duration, duration)

    def stop_and_get_array(self) -> tuple[np.ndarray, float]:
        """Stop active recording and return 16kHz mono float32 array in memory without disk I/O."""
        with self._lifecycle_lock:
            stream = None
            with self._lock:
                if not self._recording:
                    raise RuntimeError("Запись не запущена")
                duration = self._elapsed_before_pause
                if not self._paused:
                    duration += time.monotonic() - self._started_at
                self._recording = False
                self._paused = False
                chunks = list(self._chunks)
                stream_rate = self._stream_rate
                self._chunks = []
                self._current_rms = 0.0
                stream = self._stream
                self._stream = None

            if stream is not None:
                try:
                    stream.stop()
                    stream.close()
                except Exception:
                    pass

        if not chunks:
            return np.zeros(0, dtype=np.float32), 0.0

        audio = self._to_16k(np.concatenate(chunks, axis=0), stream_rate)
        actual_duration = float(len(audio)) / SAMPLE_RATE
        return audio, max(actual_duration, duration)

    def get_current_audio(self) -> tuple[np.ndarray, float]:
        """Thread-safe snapshot of recorded audio so far for realtime transcription."""
        with self._lock:
            if not self._chunks:
                return np.zeros(0, dtype=np.float32), 0.0
            chunks = list(self._chunks)
            stream_rate = self._stream_rate
        audio = self._to_16k(np.concatenate(chunks, axis=0), stream_rate)
        return audio, float(len(audio)) / SAMPLE_RATE

    def get_recent_audio(self, max_seconds: float = 34.0) -> tuple[np.ndarray, float, float]:
        """Thread-safe sliding-window snapshot of the tail of the active recording.

        Returns (audio_16k, total_duration_sec, window_start_sec).
        """
        with self._lock:
            if not self._chunks:
                return np.zeros(0, dtype=np.float32), 0.0, 0.0
            stream_rate = max(1, int(self._stream_rate))
            total_samples = sum(c.size for c in self._chunks)
            total_dur = float(total_samples) / stream_rate
            max_samples = max(stream_rate, int(round(max(2.0, float(max_seconds)) * stream_rate)))
            if total_samples <= max_samples:
                tail_chunks = list(self._chunks)
                win_start = 0.0
            else:
                # Collect only the trailing chunks needed to cover max_samples
                collected: list[np.ndarray] = []
                need = max_samples
                for chunk in reversed(self._chunks):
                    if chunk.size >= need:
                        collected.append(chunk[-need:])
                        need = 0
                        break
                    collected.append(chunk)
                    need -= chunk.size
                collected.reverse()
                tail_chunks = collected
                win_start = max(0.0, total_dur - (max_samples / stream_rate))
        audio = self._to_16k(np.concatenate(tail_chunks, axis=0), stream_rate)
        return audio, total_dur, win_start

    def get_status(self) -> dict[str, Any]:
        with self._lock:
            if not self._recording:
                return {
                    "recording": False,
                    "paused": False,
                    "elapsed": 0.0,
                    "level": 0.0,
                    "levels": [0.0] * LEVEL_HISTORY_SIZE,
                }
            elapsed = self._elapsed_before_pause
            if not self._paused:
                elapsed += time.monotonic() - self._started_at
            return {
                "recording": True,
                "paused": self._paused,
                "elapsed": round(elapsed, 2),
                "level": round(self._current_rms, 4),
                "levels": [round(v, 3) for v in self._levels],
            }
