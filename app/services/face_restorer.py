"""Local ONNX face detection (RetinaFace/SCRFD 10G) and restoration (CodeFormer, GFPGAN v1.4)."""
from __future__ import annotations

import gc
import math
import os
import threading
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

# Canonical 5-point facial landmark template for 512x512 FFHQ-aligned crops
# Order: left_eye, right_eye, nose_tip, left_mouth_corner, right_mouth_corner
FFHQ_512_TEMPLATE = np.array(
    [
        [192.98138, 239.94708],
        [318.90277, 240.19360],
        [256.63416, 314.01935],
        [201.26117, 371.41043],
        [313.08905, 371.15118],
    ],
    dtype=np.float64,
)

FACE_DETECTOR_META: dict[str, Any] = {
    "id": "retinaface_10g",
    "name": "RetinaFace 10G",
    "filename": "retinaface_10g.onnx",
    "url": "https://huggingface.co/facefusion/models-3.0.0/resolve/main/retinaface_10g.onnx",
    "sha256": "808399c3d0b40ed340634ed590ae564a7caa09e5659916923a95d4470b54ff5a",
    "min_bytes": 14_000_000,
    "size_mb": 16,
}

FACE_RESTORE_MODELS: list[dict[str, Any]] = [
    {
        "id": "codeformer",
        "name": "CodeFormer",
        "tag": "Сильное мыло",
        "desc": "Лучше всех вытягивает мелкие и сильно размытые лица (30-60 px). Есть ползунок верности оригиналу.",
        "best_for": "Сильно сжатые фото, общие планы, старые и расфокусированные снимки",
        "filename": "codeformer.onnx",
        "url": "https://huggingface.co/facefusion/models-3.0.0/resolve/main/codeformer.onnx",
        "sha256": "21710e7ab61c82683576c428e9c1b6fe1ed419586b7b39e394c3449c294b550f",
        "min_bytes": 340_000_000,
        "size_mb": 359,
        "supports_fidelity": True,
    },
    {
        "id": "gfpgan_14",
        "name": "GFPGAN v1.4",
        "tag": "Портреты",
        "desc": "Быстрое и естественное восстановление лиц среднего качества с аккуратной передачей кожи и глаз.",
        "best_for": "Портреты, фото со смартфона, умеренное мыло без сильной перерисовки черт",
        "filename": "gfpgan_1.4.onnx",
        "url": "https://huggingface.co/facefusion/models-3.0.0/resolve/main/gfpgan_1.4.onnx",
        "sha256": "accc4757b26bdb89b32b4d3500d4f79c9dff97c1dd7c7104bf9dcb95e3311385",
        "min_bytes": 310_000_000,
        "size_mb": 325,
        "supports_fidelity": False,
    },
]

FACE_RESTORE_BY_ID: dict[str, dict[str, Any]] = {m["id"]: m for m in FACE_RESTORE_MODELS}


def estimate_similarity_2d(src_pts: np.ndarray, dst_pts: np.ndarray) -> np.ndarray:
    """Estimate 3x3 homogeneous 2D similarity matrix M (rotation + uniform scale + translation) so dst ~= M @ src."""
    src = np.asarray(src_pts, dtype=np.float64)
    dst = np.asarray(dst_pts, dtype=np.float64)
    if src.shape != dst.shape or src.ndim != 2 or src.shape[1] != 2 or src.shape[0] < 2:
        raise ValueError("Expected matching (N, 2) point arrays with N >= 2")

    src_mean = src.mean(axis=0)
    dst_mean = dst.mean(axis=0)
    src_d = src - src_mean
    dst_d = dst - dst_mean

    var = float(np.sum(src_d ** 2)) / float(src.shape[0])
    if var < 1e-12:
        return np.eye(3, dtype=np.float64)

    cov = (dst_d.T @ src_d) / float(src.shape[0])
    u, s, vt = np.linalg.svd(cov)
    d_sign = np.ones(2, dtype=np.float64)
    if np.linalg.det(u) * np.linalg.det(vt) < 0:
        d_sign[1] = -1.0

    rot = u @ np.diag(d_sign) @ vt
    scale = float(np.sum(s * d_sign)) / var
    trans = dst_mean - scale * (rot @ src_mean)

    mat = np.eye(3, dtype=np.float64)
    mat[:2, :2] = scale * rot
    mat[:2, 2] = trans
    return mat


def make_soft_face_mask(size: int = 512, border: int = 56) -> Image.Image:
    """Create a smooth feathered rounded-oval L mask so restored faces blend without visible box edges."""
    sz = max(64, int(size))
    yy, xx = np.mgrid[0:sz, 0:sz].astype(np.float32)

    # Smooth rectangular border feathering
    b = float(max(8, min(border, sz // 3)))
    my = np.minimum(np.clip(yy / b, 0.0, 1.0), np.clip((sz - 1 - yy) / b, 0.0, 1.0))
    mx = np.minimum(np.clip(xx / b, 0.0, 1.0), np.clip((sz - 1 - xx) / b, 0.0, 1.0))
    rect = my * mx

    # Soft super-ellipse falloff around the head/face region to avoid square corners on neck/background
    cx = (sz - 1) * 0.5
    cy = (sz - 1) * 0.51
    rx = sz * 0.44
    ry = sz * 0.46
    nx = np.abs((xx - cx) / rx)
    ny = np.abs((yy - cy) / ry)
    dist = np.power(np.power(nx, 3.0) + np.power(ny, 3.0), 1.0 / 3.0)
    oval = np.clip((1.05 - dist) / 0.28, 0.0, 1.0)
    # Smoothstep curve for gentle transition
    oval = oval * oval * (3.0 - 2.0 * oval)

    mask = np.clip(rect * oval, 0.0, 1.0)
    return Image.fromarray(np.rint(mask * 255.0).astype(np.uint8), mode="L")


def _nms_boxes(bboxes: np.ndarray, scores: np.ndarray, iou_thresh: float = 0.4) -> list[int]:
    if len(scores) == 0:
        return []
    order = scores.argsort()[::-1]
    keep: list[int] = []
    areas = np.maximum(0.0, bboxes[:, 2] - bboxes[:, 0]) * np.maximum(0.0, bboxes[:, 3] - bboxes[:, 1])
    while order.size > 0:
        i = int(order[0])
        keep.append(i)
        if order.size == 1:
            break
        rest = order[1:]
        xx1 = np.maximum(bboxes[i, 0], bboxes[rest, 0])
        yy1 = np.maximum(bboxes[i, 1], bboxes[rest, 1])
        xx2 = np.minimum(bboxes[i, 2], bboxes[rest, 2])
        yy2 = np.minimum(bboxes[i, 3], bboxes[rest, 3])
        inter = np.maximum(0.0, xx2 - xx1) * np.maximum(0.0, yy2 - yy1)
        iou = inter / np.maximum(areas[i] + areas[rest] - inter, 1e-6)
        order = rest[iou <= iou_thresh]
    return keep


class FaceRestorer:
    """Manages RetinaFace 10G + CodeFormer / GFPGAN v1.4 ONNX sessions for face restoration."""

    def __init__(self, models_dir: Path) -> None:
        self._models_dir = Path(models_dir)
        self._lock = threading.RLock()
        self._det_session: Any = None
        self._det_dev: str | None = None
        self._face_session: Any = None
        self._face_key: tuple[str, str] | None = None
        self._soft_mask_512 = make_soft_face_mask(512, border=56)

    def unload(self) -> bool:
        with self._lock:
            had = self._det_session is not None or self._face_session is not None
            self._det_session = None
            self._det_dev = None
            self._face_session = None
            self._face_key = None
        if had:
            gc.collect()
        return had

    def unload_model(self, model_id: str) -> None:
        with self._lock:
            if self._face_key and self._face_key[0] == model_id:
                self._face_session = None
                self._face_key = None
                gc.collect()

    @staticmethod
    def _create_session(model_path: Path, providers: list[str], resolved_dev: str) -> tuple[Any, str]:
        import onnxruntime as ort

        sess_opts = ort.SessionOptions()
        sess_opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        if resolved_dev == "cpu":
            sess_opts.intra_op_num_threads = max(1, (os.cpu_count() or 4) // 2)
        try:
            sess = ort.InferenceSession(str(model_path), sess_options=sess_opts, providers=providers)
            return sess, resolved_dev
        except Exception:
            if resolved_dev != "cpu":
                sess = ort.InferenceSession(
                    str(model_path), sess_options=sess_opts, providers=["CPUExecutionProvider"]
                )
                return sess, "cpu"
            raise

    def _ensure_detector(self, providers: list[str], resolved_dev: str) -> Any:
        det_path = self._models_dir / FACE_DETECTOR_META["filename"]
        if not det_path.is_file() or det_path.stat().st_size < int(FACE_DETECTOR_META["min_bytes"]):
            raise RuntimeError("Детектор лиц RetinaFace 10G не скачан. Скачай модель восстановления лиц заново.")
        with self._lock:
            if self._det_session is not None and self._det_dev == resolved_dev:
                return self._det_session
            old = self._det_session
            self._det_session = None
            self._det_dev = None
        if old is not None:
            del old
            gc.collect()
        sess, _actual_dev = self._create_session(det_path, providers, resolved_dev)
        with self._lock:
            self._det_session = sess
            self._det_dev = resolved_dev
        return sess

    def _ensure_restorer(self, model_id: str, providers: list[str], resolved_dev: str) -> Any:
        meta = FACE_RESTORE_BY_ID.get(model_id)
        if not meta:
            raise RuntimeError(f"Неизвестная модель восстановления лиц: {model_id}")
        model_path = self._models_dir / meta["filename"]
        if not model_path.is_file() or model_path.stat().st_size < int(meta["min_bytes"]):
            raise RuntimeError(f"Модель {meta['name']} не установлена. Скачай её в блоке восстановления лиц.")
        key = (model_id, resolved_dev)
        with self._lock:
            if self._face_session is not None and self._face_key == key:
                return self._face_session
            old = self._face_session
            self._face_session = None
            self._face_key = None
        if old is not None:
            del old
            gc.collect()
        sess, _actual_dev = self._create_session(model_path, providers, resolved_dev)
        with self._lock:
            self._face_session = sess
            self._face_key = key
        return sess

    def detect_faces(
        self,
        rgb_pil: Image.Image,
        *,
        providers: list[str],
        resolved_dev: str,
        score_thresh: float = 0.45,
        nms_thresh: float = 0.4,
    ) -> list[dict[str, Any]]:
        """Detect faces and 5 facial keypoints in an RGB PIL image using RetinaFace/SCRFD 10G."""
        sess = self._ensure_detector(providers, resolved_dev)
        w, h = rgb_pil.size
        if w < 16 or h < 16:
            return []

        in_size = 640
        scale = min(in_size / float(w), in_size / float(h))
        nw = max(1, int(round(w * scale)))
        nh = max(1, int(round(h * scale)))
        resized = rgb_pil.resize((nw, nh), Image.Resampling.BILINEAR)
        canvas = np.zeros((in_size, in_size, 3), dtype=np.float32)
        canvas[:nh, :nw, :] = np.asarray(resized, dtype=np.float32)

        blob = (canvas - 127.5) / 128.0
        blob = np.transpose(blob, (2, 0, 1))[None, :, :, :]
        inp_name = sess.get_inputs()[0].name
        outs = sess.run(None, {inp_name: blob})
        if len(outs) < 9:
            return []

        scores_parts: list[np.ndarray] = []
        bboxes_parts: list[np.ndarray] = []
        kpss_parts: list[np.ndarray] = []

        for idx, stride in enumerate((8, 16, 32)):
            sc = np.asarray(outs[idx], dtype=np.float32).reshape(-1)
            bb = np.asarray(outs[idx + 3], dtype=np.float32) * float(stride)
            kp = np.asarray(outs[idx + 6], dtype=np.float32) * float(stride)
            fh = in_size // stride
            fw = in_size // stride
            centers = np.stack(np.mgrid[:fh, :fw][::-1], axis=-1).astype(np.float32) * float(stride)
            centers = np.repeat(centers.reshape(-1, 2), 2, axis=0)
            if len(centers) != len(sc):
                continue
            keep = np.where(sc >= score_thresh)[0]
            if keep.size == 0:
                continue
            c = centers[keep]
            b = bb[keep]
            x1 = c[:, 0] - b[:, 0]
            y1 = c[:, 1] - b[:, 1]
            x2 = c[:, 0] + b[:, 2]
            y2 = c[:, 1] + b[:, 3]
            k = kp[keep].reshape(-1, 5, 2) + c[:, None, :]
            scores_parts.append(sc[keep])
            bboxes_parts.append(np.stack([x1, y1, x2, y2], axis=-1) / scale)
            kpss_parts.append(k / scale)

        if not scores_parts:
            return []

        scores = np.concatenate(scores_parts, axis=0)
        bboxes = np.concatenate(bboxes_parts, axis=0)
        kpss = np.concatenate(kpss_parts, axis=0)
        keep_idx = _nms_boxes(bboxes, scores, iou_thresh=nms_thresh)

        faces: list[dict[str, Any]] = []
        for ki in keep_idx:
            box = bboxes[ki]
            bw = float(box[2] - box[0])
            bh = float(box[3] - box[1])
            if bw < 10.0 or bh < 10.0:
                continue
            faces.append(
                {
                    "score": float(scores[ki]),
                    "bbox": box.astype(np.float64),
                    "kps": kpss[ki].astype(np.float64),
                }
            )
        # Sort left-to-right for deterministic blending order
        faces.sort(key=lambda f: float(f["bbox"][0]))
        return faces

    def restore_faces(
        self,
        src_rgb_pil: Image.Image,
        upscaled_rgb_pil: Image.Image,
        *,
        model_id: str,
        fidelity: float = 0.55,
        strength: float = 0.85,
        providers: list[str],
        resolved_dev: str,
        cancel_event: threading.Event | None = None,
    ) -> tuple[Image.Image, int]:
        """Detect faces on src_rgb_pil, restore each aligned 512x512 crop, and blend onto upscaled_rgb_pil."""
        mid = str(model_id or "").strip().lower()
        if mid not in FACE_RESTORE_BY_ID:
            return upscaled_rgb_pil, 0

        eff_strength = max(0.0, min(1.0, float(strength)))
        if eff_strength <= 0.01:
            return upscaled_rgb_pil, 0

        src_rgb = src_rgb_pil if src_rgb_pil.mode == "RGB" else src_rgb_pil.convert("RGB")
        dst_rgb = upscaled_rgb_pil if upscaled_rgb_pil.mode == "RGB" else upscaled_rgb_pil.convert("RGB")
        src_w, src_h = src_rgb.size
        dst_w, dst_h = dst_rgb.size

        faces = self.detect_faces(src_rgb, providers=providers, resolved_dev=resolved_dev)
        if not faces:
            return dst_rgb, 0

        sess = self._ensure_restorer(mid, providers, resolved_dev)
        is_codeformer = mid == "codeformer"
        w_val = max(0.0, min(1.0, float(fidelity)))
        weight_arr = np.array(w_val, dtype=np.float64)

        # Keep full output image in uint8 and convert only tight face ROIs to float32 (~16x less RAM on 4K->16K)
        out_u8 = np.array(dst_rgb, dtype=np.uint8, copy=True)
        scale_x = float(dst_w) / float(max(1, src_w))
        scale_y = float(dst_h) / float(max(1, src_h))
        inv_scale = np.array(
            [
                [1.0 / scale_x, 0.0, 0.0],
                [0.0, 1.0 / scale_y, 0.0],
                [0.0, 0.0, 1.0],
            ],
            dtype=np.float64,
        )
        corners_512 = np.array(
            [[0.0, 0.0, 1.0], [512.0, 0.0, 1.0], [512.0, 512.0, 1.0], [0.0, 512.0, 1.0]],
            dtype=np.float64,
        )

        restored_count = 0
        for face in faces:
            if cancel_event is not None and cancel_event.is_set():
                raise RuntimeError("Апскейл отменён")

            # Align directly from uncorrupted source image so base upscaler artifacts do not distort the face
            mat_src = estimate_similarity_2d(face["kps"], FFHQ_512_TEMPLATE)
            try:
                mat_src_inv = np.linalg.inv(mat_src)
            except np.linalg.LinAlgError:
                continue

            aligned_crop = src_rgb.transform(
                (512, 512),
                Image.Transform.AFFINE,
                tuple(mat_src_inv[:2, :].reshape(-1)),
                resample=Image.Resampling.BICUBIC,
            )

            inp_hwc = (np.asarray(aligned_crop, dtype=np.float32) / 255.0 - 0.5) / 0.5
            inp_nchw = np.transpose(inp_hwc, (2, 0, 1))[None, :, :, :]
            if is_codeformer:
                raw_out = sess.run(["output"], {"input": inp_nchw, "weight": weight_arr})[0]
            else:
                raw_out = sess.run(["output"], {"input": inp_nchw})[0]

            res_hwc = np.clip(np.transpose(raw_out[0], (1, 2, 0)) * 0.5 + 0.5, 0.0, 1.0)
            res_pil = Image.fromarray(np.rint(res_hwc * 255.0).astype(np.uint8), mode="RGB")

            # Map 512x512 face back into upscaled image space using tight ROI for speed & low RAM
            mat_dst_to_512 = mat_src @ inv_scale
            try:
                mat_512_to_dst = np.linalg.inv(mat_dst_to_512)
            except np.linalg.LinAlgError:
                continue

            dst_corners = (mat_512_to_dst @ corners_512.T).T
            x0 = max(0, int(math.floor(float(dst_corners[:, 0].min()))) - 2)
            y0 = max(0, int(math.floor(float(dst_corners[:, 1].min()))) - 2)
            x1 = min(dst_w, int(math.ceil(float(dst_corners[:, 0].max()))) + 2)
            y1 = min(dst_h, int(math.ceil(float(dst_corners[:, 1].max()))) + 2)
            roi_w = x1 - x0
            roi_h = y1 - y0
            if roi_w <= 2 or roi_h <= 2:
                continue

            # PIL AFFINE transform maps ROI pixel (rx, ry) -> full dst pixel (rx + x0, ry + y0) -> 512 space
            roi_shift = np.array(
                [[1.0, 0.0, float(x0)], [0.0, 1.0, float(y0)], [0.0, 0.0, 1.0]],
                dtype=np.float64,
            )
            mat_roi_to_512 = mat_dst_to_512 @ roi_shift
            coeffs = tuple(mat_roi_to_512[:2, :].reshape(-1))

            warped_face = res_pil.transform((roi_w, roi_h), Image.Transform.AFFINE, coeffs, resample=Image.Resampling.BICUBIC)
            warped_mask = self._soft_mask_512.transform((roi_w, roi_h), Image.Transform.AFFINE, coeffs, resample=Image.Resampling.BILINEAR)

            mask_f = ((np.asarray(warped_mask, dtype=np.float32) / 255.0) * eff_strength)[:, :, None]
            face_f = np.asarray(warped_face, dtype=np.float32)
            roi_bg_f = out_u8[y0:y1, x0:x1, :].astype(np.float32)
            blended_roi = roi_bg_f * (1.0 - mask_f) + face_f * mask_f
            out_u8[y0:y1, x0:x1, :] = np.clip(np.rint(blended_roi), 0.0, 255.0).astype(np.uint8)
            restored_count += 1

        return Image.fromarray(out_u8, mode="RGB"), restored_count
