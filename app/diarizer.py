from __future__ import annotations

import threading
from typing import Any, Callable

import numpy as np

SAMPLE_RATE = 16000
WESPEAKER_REPO = "Wespeaker/wespeaker-voxceleb-resnet34-LM"
WESPEAKER_FILE = "voxceleb_resnet34_LM.onnx"

# Average-linkage cosine similarity threshold for WeSpeaker ResNet34-LM
# Same speaker utterances typically score 0.60..0.88; different speakers score -0.05..0.48.
DEFAULT_NEURAL_SIM_THRESHOLD = 0.52
DEFAULT_FALLBACK_SIM_THRESHOLD = 0.84
MAX_AUTO_SPEAKERS = 8

_FRAME_LEN = int(round(SAMPLE_RATE * 0.025))  # 400 samples (25 ms)
_FRAME_SHIFT = int(round(SAMPLE_RATE * 0.010))  # 160 samples (10 ms)
_N_FFT = 512
_NUM_MEL_BINS = 80


def _build_povey_window(frame_len: int = _FRAME_LEN) -> np.ndarray:
    n = np.arange(frame_len, dtype=np.float32)
    return np.power(0.5 - 0.5 * np.cos(2.0 * np.pi * n / (frame_len - 1)), 0.85).astype(
        np.float32
    )


def _build_kaldi_mel_fb(
    sample_rate: int = SAMPLE_RATE,
    n_fft: int = _N_FFT,
    num_mel_bins: int = _NUM_MEL_BINS,
    low_freq: float = 20.0,
) -> np.ndarray:
    low_mel = 1127.0 * np.log(1.0 + low_freq / 700.0)
    high_mel = 1127.0 * np.log(1.0 + (sample_rate / 2.0) / 700.0)
    mel_pts = np.linspace(low_mel, high_mel, num_mel_bins + 2)
    fft_freqs = np.fft.rfftfreq(n_fft, d=1.0 / sample_rate)
    fft_mels = 1127.0 * np.log(1.0 + fft_freqs / 700.0)
    fb = np.zeros((num_mel_bins, fft_freqs.size), dtype=np.float32)
    for m in range(num_mel_bins):
        left, center, right = mel_pts[m], mel_pts[m + 1], mel_pts[m + 2]
        up = (fft_mels - left) / max(1e-6, center - left)
        down = (right - fft_mels) / max(1e-6, right - center)
        fb[m] = np.maximum(0.0, np.minimum(up, down))
    return fb


_POVEY_WINDOW = _build_povey_window()
_MEL_FB_T = _build_kaldi_mel_fb().T


def compute_kaldi_fbank(audio_16k: np.ndarray) -> np.ndarray:
    """Compute 80-dim Kaldi log-mel filterbank features with CMN for WeSpeaker."""
    sig = audio_16k.astype(np.float32, copy=False) * 32768.0
    if sig.size < _FRAME_LEN:
        sig = np.pad(sig, (0, _FRAME_LEN - sig.size))
    num_frames = 1 + (sig.size - _FRAME_LEN) // _FRAME_SHIFT
    idx = np.arange(_FRAME_LEN)[None, :] + np.arange(num_frames)[:, None] * _FRAME_SHIFT
    frames = sig[idx].copy()

    # Per-frame DC removal and pre-emphasis (0.97)
    frames -= frames.mean(axis=1, keepdims=True)
    frames[:, 1:] -= 0.97 * frames[:, :-1]
    frames[:, 0] *= 1.0 - 0.97
    frames *= _POVEY_WINDOW[None, :]

    spec = np.fft.rfft(frames, n=_N_FFT, axis=1)
    power = (spec.real * spec.real + spec.imag * spec.imag).astype(np.float32)
    mel_e = np.maximum(power @ _MEL_FB_T, np.finfo(np.float32).eps)
    feats = np.log(mel_e).astype(np.float32)

    # Cepstral mean normalization (required by WeSpeaker)
    feats -= feats.mean(axis=0, keepdims=True)
    return feats


def _trim_silence(chunk: np.ndarray) -> np.ndarray:
    """Trim leading/trailing near-silence frames to keep embeddings focused on speech."""
    if chunk.size < int(0.5 * SAMPLE_RATE):
        return chunk
    win = 320  # 20 ms
    n = chunk.size // win
    if n < 10:
        return chunk
    rms = np.sqrt(np.mean(chunk[: n * win].reshape(n, win) ** 2, axis=1))
    peak = float(rms.max())
    if peak <= 1e-5:
        return chunk
    active = np.where(rms >= peak * 0.08)[0]
    if active.size == 0:
        return chunk
    i0 = max(0, int(active[0]) - 2) * win
    i1 = min(chunk.size, (int(active[-1]) + 3) * win)
    trimmed = chunk[i0:i1]
    return trimmed if trimmed.size >= int(0.4 * SAMPLE_RATE) else chunk


def _fallback_acoustic_embedding(audio_16k: np.ndarray) -> np.ndarray:
    """Pure-NumPy acoustic speaker descriptor used only if ONNX model cannot be loaded."""
    feats = compute_kaldi_fbank(audio_16k)
    mean_f = feats.mean(axis=0)
    std_f = feats.std(axis=0)
    if feats.shape[0] > 2:
        delta = np.diff(feats, axis=0)
        delta_std = delta.std(axis=0)
    else:
        delta_std = np.zeros_like(mean_f)
    vec = np.concatenate([mean_f, std_f * 0.7, delta_std * 0.5]).astype(np.float32)
    norm = float(np.linalg.norm(vec))
    return vec / (norm + 1e-8)


def split_segment_by_words(
    seg_start: float,
    seg_end: float,
    seg_text: str,
    words: list[Any] | None,
) -> list[dict[str, Any]]:
    """Split a Whisper segment on pauses / sentence boundaries to catch mid-segment speaker turns."""
    clean_text = (seg_text or "").strip()
    if not clean_text:
        return []
    if not words:
        return [
            {
                "start": round(float(seg_start), 2),
                "end": round(float(seg_end), 2),
                "text": clean_text,
            }
        ]

    chunks: list[dict[str, Any]] = []
    cur_words: list[str] = []
    cur_start: float | None = None
    cur_end: float = float(seg_start)

    for w in words:
        w_text = str(getattr(w, "word", "") or "")
        if not w_text.strip():
            continue
        w_start = float(getattr(w, "start", cur_end) or cur_end)
        w_end = float(getattr(w, "end", w_start) or w_start)

        if cur_start is not None:
            gap = w_start - cur_end
            prev_text = "".join(cur_words).rstrip()
            ends_sentence = bool(prev_text) and prev_text[-1] in ".?!…"
            cur_dur = cur_end - cur_start

            should_split = (
                gap >= 0.45
                or (ends_sentence and gap >= 0.20 and cur_dur >= 0.45)
                or (ends_sentence and cur_dur >= 5.0)
            )
            if should_split:
                joined = "".join(cur_words).strip()
                if joined:
                    chunks.append(
                        {
                            "start": round(cur_start, 2),
                            "end": round(cur_end, 2),
                            "text": joined,
                        }
                    )
                cur_words = []
                cur_start = None

        if cur_start is None:
            cur_start = w_start
        cur_words.append(w_text)
        cur_end = max(w_end, cur_start)

    if cur_words and cur_start is not None:
        joined = "".join(cur_words).strip()
        if joined:
            chunks.append(
                {
                    "start": round(cur_start, 2),
                    "end": round(cur_end, 2),
                    "text": joined,
                }
            )

    if not chunks:
        return [
            {
                "start": round(float(seg_start), 2),
                "end": round(float(seg_end), 2),
                "text": clean_text,
            }
        ]
    return chunks


def _agglomerative_cosine_cluster(
    embeddings: np.ndarray,
    *,
    num_speakers: int = 0,
    sim_threshold: float = DEFAULT_NEURAL_SIM_THRESHOLD,
    max_speakers: int = MAX_AUTO_SPEAKERS,
) -> list[int]:
    """Average-linkage agglomerative clustering on L2-normalized embeddings."""
    n = embeddings.shape[0]
    if n == 0:
        return []
    if n == 1:
        return [0]

    sim_matrix = embeddings @ embeddings.T
    clusters: list[list[int]] = [[i] for i in range(n)]

    target_k = max(0, int(num_speakers))
    if target_k == 1:
        return [0] * n

    while len(clusters) > 1:
        if target_k > 0 and len(clusters) <= target_k:
            break

        best_sim = -2.0
        best_pair = (0, 1)
        m = len(clusters)
        for a in range(m):
            ca = clusters[a]
            for b in range(a + 1, m):
                cb = clusters[b]
                avg_sim = float(sim_matrix[np.ix_(ca, cb)].mean())
                if avg_sim > best_sim:
                    best_sim = avg_sim
                    best_pair = (a, b)

        if target_k == 0 and best_sim < sim_threshold and len(clusters) <= max_speakers:
            break

        a, b = best_pair
        clusters[a].extend(clusters[b])
        clusters.pop(b)

    labels = [0] * n
    for cid, members in enumerate(clusters):
        for idx in members:
            labels[idx] = cid

    # One centroid refinement pass to clean up boundary assignments
    if len(clusters) > 1:
        centroids = []
        for members in clusters:
            c = embeddings[members].mean(axis=0)
            c /= float(np.linalg.norm(c)) + 1e-8
            centroids.append(c)
        c_mat = np.stack(centroids, axis=0)
        sims = embeddings @ c_mat.T
        refined = [int(np.argmax(sims[i])) for i in range(n)]
        # Keep refinement only if no cluster became empty when target_k was forced
        if target_k == 0 or len(set(refined)) == len(clusters):
            labels = refined

    return labels


class SpeakerDiarizer:
    """Offline speaker diarizer powered by WeSpeaker ResNet34-LM ONNX."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._session: Any = None
        self._use_fallback = False

    def _ensure_session(
        self, on_status: Callable[[str], None] | None = None
    ) -> Any | None:
        with self._lock:
            if self._session is not None:
                return self._session
            if self._use_fallback:
                return None

            try:
                import onnxruntime as ort
                from huggingface_hub import hf_hub_download

                if on_status:
                    on_status("Загрузка модели разделения голосов (~25 МБ)...")

                model_path = hf_hub_download(WESPEAKER_REPO, WESPEAKER_FILE)
                sess_opts = ort.SessionOptions()
                sess_opts.intra_op_num_threads = 4
                sess_opts.inter_op_num_threads = 1
                self._session = ort.InferenceSession(
                    model_path,
                    sess_options=sess_opts,
                    providers=["CPUExecutionProvider"],
                )
                return self._session
            except Exception:
                # Offline before first download or runtime error -> graceful acoustic fallback
                self._use_fallback = True
                return None

    def _extract_embedding(self, chunk: np.ndarray, session: Any | None) -> np.ndarray:
        trimmed = _trim_silence(chunk)
        # Cap segment length to 6 seconds for consistent speed & memory
        max_samples = 6 * SAMPLE_RATE
        if trimmed.size > max_samples:
            offset = (trimmed.size - max_samples) // 2
            trimmed = trimmed[offset : offset + max_samples]

        if session is not None:
            feats = compute_kaldi_fbank(trimmed)
            emb = session.run(["embs"], {"feats": feats[None, :, :]})[0][0]
            emb = emb.astype(np.float32, copy=False)
            return emb / (float(np.linalg.norm(emb)) + 1e-8)

        return _fallback_acoustic_embedding(trimmed)

    def diarize(
        self,
        audio_16k: np.ndarray,
        segments: list[dict[str, Any]],
        *,
        num_speakers: int = 0,
        on_status: Callable[[str], None] | None = None,
    ) -> tuple[list[dict[str, Any]], dict[str, str]]:
        """Assign speaker IDs ('speaker_1', 'speaker_2', ...) to segments.

        Returns (updated_segments, speakers_map) where speakers_map maps
        speaker_id -> default Russian label ('Человек 1', 'Человек 2', ...).
        """
        if not segments:
            return segments, {}

        session = self._ensure_session(on_status=on_status)
        if on_status:
            on_status("Определение собеседников...")

        sim_threshold = (
            DEFAULT_NEURAL_SIM_THRESHOLD
            if session is not None
            else DEFAULT_FALLBACK_SIM_THRESHOLD
        )

        # Compute embeddings for segments with enough audio
        total_samples = audio_16k.size
        seg_embs: list[np.ndarray | None] = [None] * len(segments)
        seg_durs: list[float] = [0.0] * len(segments)
        anchor_indices: list[int] = []
        short_indices: list[int] = []

        for idx, seg in enumerate(segments):
            s0 = max(0, int(round(float(seg.get("start", 0.0)) * SAMPLE_RATE)))
            s1 = min(total_samples, int(round(float(seg.get("end", 0.0)) * SAMPLE_RATE)))
            if s1 <= s0:
                continue
            dur = (s1 - s0) / SAMPLE_RATE
            seg_durs[idx] = dur
            chunk = audio_16k[s0:s1]
            if dur >= 0.65:
                seg_embs[idx] = self._extract_embedding(chunk, session)
                anchor_indices.append(idx)
            elif dur >= 0.25:
                seg_embs[idx] = self._extract_embedding(chunk, session)
                short_indices.append(idx)

        # If all segments are short (< 0.65s), promote short ones to anchors
        if not anchor_indices and short_indices:
            anchor_indices = list(short_indices)
            short_indices = []

        raw_labels: list[int | None] = [None] * len(segments)
        centroids: dict[int, np.ndarray] = {}

        if anchor_indices:
            emb_mat = np.stack([seg_embs[i] for i in anchor_indices], axis=0)  # type: ignore[arg-type]
            cluster_ids = _agglomerative_cosine_cluster(
                emb_mat,
                num_speakers=num_speakers,
                sim_threshold=sim_threshold,
            )
            cluster_members: dict[int, list[np.ndarray]] = {}
            for seg_i, cid in zip(anchor_indices, cluster_ids):
                raw_labels[seg_i] = cid
                cluster_members.setdefault(cid, []).append(seg_embs[seg_i])  # type: ignore[arg-type]

            for cid, vecs in cluster_members.items():
                c = np.mean(np.stack(vecs, axis=0), axis=0)
                centroids[cid] = c / (float(np.linalg.norm(c)) + 1e-8)

            # Assign short segments to best-matching cluster centroid
            for idx in short_indices:
                emb = seg_embs[idx]
                if emb is None or not centroids:
                    continue
                best_cid = max(centroids, key=lambda c: float(emb @ centroids[c]))
                best_sim = float(emb @ centroids[best_cid])
                if best_sim >= 0.30:
                    raw_labels[idx] = best_cid

        # Fill any unassigned (tiny) segments from temporally nearest assigned neighbor
        assigned_indices = [i for i, lbl in enumerate(raw_labels) if lbl is not None]
        if not assigned_indices:
            raw_labels = [0] * len(segments)
        else:
            for i, lbl in enumerate(raw_labels):
                if lbl is not None:
                    continue
                mid_i = 0.5 * (float(segments[i]["start"]) + float(segments[i]["end"]))
                nearest = min(
                    assigned_indices,
                    key=lambda j: abs(
                        0.5 * (float(segments[j]["start"]) + float(segments[j]["end"])) - mid_i
                    ),
                )
                raw_labels[i] = raw_labels[nearest]

        # Anti-flicker smoothing for very short isolated middle turns (< 0.8s)
        if len(raw_labels) >= 3 and len(centroids) > 1:
            for i in range(1, len(raw_labels) - 1):
                if (
                    seg_durs[i] < 0.8
                    and raw_labels[i - 1] == raw_labels[i + 1]
                    and raw_labels[i] != raw_labels[i - 1]
                ):
                    emb = seg_embs[i]
                    neighbor_cid = raw_labels[i - 1]
                    cur_cid = raw_labels[i]
                    if (
                        emb is None
                        or neighbor_cid is None
                        or cur_cid is None
                        or neighbor_cid not in centroids
                        or cur_cid not in centroids
                    ):
                        raw_labels[i] = neighbor_cid
                    else:
                        sim_neighbor = float(emb @ centroids[neighbor_cid])
                        sim_cur = float(emb @ centroids[cur_cid])
                        if (sim_cur - sim_neighbor) < 0.08:
                            raw_labels[i] = neighbor_cid

        # Renumber speakers chronologically by first appearance: speaker_1, speaker_2, ...
        cid_to_speaker_id: dict[int, str] = {}
        speakers_map: dict[str, str] = {}
        next_num = 1
        updated_segments: list[dict[str, Any]] = []

        for seg, cid in zip(segments, raw_labels):
            cid_int = 0 if cid is None else int(cid)
            if cid_int not in cid_to_speaker_id:
                spk_id = f"speaker_{next_num}"
                cid_to_speaker_id[cid_int] = spk_id
                speakers_map[spk_id] = f"Человек {next_num}"
                next_num += 1
            new_seg = dict(seg)
            new_seg["speaker"] = cid_to_speaker_id[cid_int]
            updated_segments.append(new_seg)

        return updated_segments, speakers_map
