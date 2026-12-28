from __future__ import annotations

import math
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from fractions import Fraction
from pathlib import Path
from typing import Any

import av
import numpy as np
from PIL import Image

from app.media_utils import (
    detect_sequence_in_folder,
    format_frame_ranges,
    load_image_pil,
    parse_sequence_filename,
)
from app.render_domain import sanitize_settings_patch, scan_scene_frames
from app.services.converter_service import ConverterService, extract_color_palette
from app.services.viewer_service import ViewerService


class _FakeHostAPI:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict[str, Any]]] = []
        self._lock = threading.Lock()
        self.done_event = threading.Event()
        self._done_names: set[str] = set()

    def watch_done(self, *names: str) -> None:
        self._done_names = set(names)
        self.done_event.clear()

    def _emit(self, event_name: str, payload: dict[str, Any], target: str = "main") -> None:
        with self._lock:
            self.events.append((event_name, payload))
        if event_name in self._done_names:
            self.done_event.set()


def _create_test_png(path: Path, size: tuple[int, int] = (64, 48), color: tuple[int, ...] = (59, 130, 246, 255)) -> None:
    mode = "RGBA" if len(color) == 4 else "RGB"
    img = Image.new(mode, size, color)
    if mode == "RGBA":
        # Add a transparent corner so alpha channel is non-trivial
        px = img.load()
        for y in range(min(12, size[1])):
            for x in range(min(12, size[0])):
                px[x, y] = (0, 0, 0, 0)
    img.save(path, format="PNG")


def _create_test_exr(path: Path, width: int = 32, height: int = 24) -> None:
    """Write a genuine HDR float32 RGBA OpenEXR file via PyAV."""
    frame = av.VideoFrame(width, height, "gbrapf32le")
    g = np.full((height, width), 0.5, dtype=np.float32)
    b = np.full((height, width), 0.25, dtype=np.float32)
    r = np.full((height, width), 2.5, dtype=np.float32)  # HDR value > 1.0
    a = np.full((height, width), 1.0, dtype=np.float32)
    a[:8, :8] = 0.0  # Transparent patch
    for idx, arr in enumerate((g, b, r, a)):
        plane = frame.planes[idx]
        row_floats = plane.line_size // 4
        padded = np.zeros((height, row_floats), dtype=np.float32)
        padded[:, :width] = arr
        plane.update(padded.tobytes())

    with av.open(str(path), mode="w", format="image2") as container:
        stream = container.add_stream("exr")
        stream.codec_context.width = width
        stream.codec_context.height = height
        stream.codec_context.pix_fmt = "gbrapf32le"
        for pkt in stream.encode(frame):
            container.mux(pkt)
        for pkt in stream.encode(None):
            container.mux(pkt)


def _create_test_video_with_audio(path: Path, width: int = 64, height: int = 48, fps: int = 24, frames: int = 24) -> None:
    with av.open(str(path), mode="w") as container:
        v_stream = container.add_stream("libx264", rate=Fraction(fps, 1))
        v_stream.codec_context.width = width
        v_stream.codec_context.height = height
        v_stream.codec_context.pix_fmt = "yuv420p"

        a_stream = container.add_stream("aac", rate=48000)
        a_stream.codec_context.layout = "stereo"

        for i in range(frames):
            img = Image.new("RGB", (width, height), ((i * 10) % 255, 80, 180))
            vf = av.VideoFrame.from_image(img).reformat(format="yuv420p")
            for pkt in v_stream.encode(vf):
                container.mux(pkt)
        for pkt in v_stream.encode(None):
            container.mux(pkt)

        # 1 second of 440 Hz stereo sine wave
        n_samples = 48000
        t = np.arange(n_samples, dtype=np.float32) / 48000.0
        wave = (0.3 * np.sin(2 * math.pi * 440.0 * t)).astype(np.float32)
        chunk = 1024
        for offset in range(0, n_samples, chunk):
            seg = wave[offset : offset + chunk]
            stereo = np.vstack([seg, seg])  # planar fltp (2, N)
            af = av.AudioFrame.from_ndarray(stereo, format="fltp", layout="stereo")
            af.sample_rate = 48000
            for pkt in a_stream.encode(af):
                container.mux(pkt)
        for pkt in a_stream.encode(None):
            container.mux(pkt)


class FrameCheckerTests(unittest.TestCase):
    def test_format_frame_ranges(self) -> None:
        self.assertEqual(format_frame_ranges([12, 13, 14, 15, 48]), "12-15, 48")
        self.assertEqual(format_frame_ranges([10, 12, 14, 20], step=2), "10-14, 20")
        self.assertEqual(format_frame_ranges([]), "")

    def test_scan_scene_frames_missing_and_corrupt(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            # Create frames 1..20 except 12..15 and 18 (missing); make frame 5 empty (0 bytes) and frame 7 tiny (<15% median)
            for f in range(1, 21):
                if f in (12, 13, 14, 15, 18):
                    continue
                fp = d / f"Scene_{f:04d}.png"
                if f == 5:
                    fp.write_bytes(b"")
                elif f == 7:
                    fp.write_bytes(b"x" * 100)  # tiny compared to 20KB
                else:
                    fp.write_bytes(b"A" * 20000)

            res = scan_scene_frames(str(d), 1, 20, frame_step=1, scene_name="Scene")
            self.assertTrue(res["ok"])
            self.assertEqual(res["total_expected"], 20)
            self.assertEqual(res["found_count"], 15)
            self.assertEqual(res["missing_frames"], [12, 13, 14, 15, 18])
            self.assertEqual(res["missing_ranges"], "12-15, 18")
            self.assertEqual(res["corrupt_frames"], [5, 7])
            self.assertEqual(res["status"], "issues")
            self.assertTrue(res["has_sequence"])

    def test_scan_scene_frames_all_ok(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            for f in (1, 3, 5, 7):
                (d / f"Shot_{f:04d}.exr").write_bytes(b"B" * 8000)
            res = scan_scene_frames(str(d), 1, 7, frame_step=2, scene_name="Shot")
            self.assertEqual(res["status"], "ok")
            self.assertEqual(res["missing_count"], 0)
            self.assertEqual(res["corrupt_count"], 0)
            self.assertEqual(res["detected_format"], "EXR")

    def test_settings_accept_new_active_tools(self) -> None:
        for tool in ("render", "transcriber", "viewer", "converter"):
            self.assertEqual(sanitize_settings_patch({"active_tool": tool})["active_tool"], tool)

    def test_parse_sequence_filename_hyphen_and_negative(self) -> None:
        self.assertEqual(parse_sequence_filename("shot-0001.png"), ("shot-", 1, ".png", 4))
        self.assertEqual(parse_sequence_filename("shot-0002.png"), ("shot-", 2, ".png", 4))
        self.assertEqual(parse_sequence_filename("render-100.exr"), ("render-", 100, ".exr", 3))
        self.assertEqual(parse_sequence_filename("my-scene-0042.png"), ("my-scene-", 42, ".png", 4))
        self.assertEqual(parse_sequence_filename("shot_-0001.png"), ("shot_", -1, ".png", 4))
        self.assertEqual(parse_sequence_filename("shot--0001.png"), ("shot-", -1, ".png", 4))
        self.assertEqual(parse_sequence_filename("-0005.png"), ("", -5, ".png", 4))
        self.assertEqual(parse_sequence_filename("0001.png"), ("", 1, ".png", 4))

    def test_scan_scene_frames_with_hyphen_separator(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            for f in (1, 2, 3):
                (d / f"shot-{f:04d}.png").write_bytes(b"X" * 4096)
            res = scan_scene_frames(str(d), 1, 3, frame_step=1, scene_name="shot")
            self.assertTrue(res["ok"])
            self.assertEqual(res["status"], "ok")
            self.assertEqual(res["found_count"], 3)
            self.assertEqual(res["missing_frames"], [])


class ExrAndViewerTests(unittest.TestCase):
    def test_exr_decode_and_viewer_http_server(self) -> None:
        host = _FakeHostAPI()
        viewer = ViewerService(host)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                d = Path(tmp)
                exr_path = d / "render_0001.exr"
                _create_test_exr(exr_path)

                # Direct EXR decode check
                img, meta = load_image_pil(exr_path, tone_map="reinhard")
                self.assertEqual(img.size, (32, 24))
                self.assertEqual(img.mode, "RGBA")
                self.assertEqual(meta["format"], "EXR")
                self.assertTrue(meta["has_alpha"])
                # Transparent corner preserved
                self.assertEqual(img.getpixel((2, 2))[3], 0)
                # HDR red pixel tone-mapped smoothly below 255
                r, g, b, a = img.getpixel((20, 12))
                self.assertGreater(r, g)
                self.assertEqual(a, 255)

                # ViewerService inspect + HTTP fetch
                info = viewer.inspect_image(str(exr_path))
                self.assertTrue(info["ok"])
                self.assertEqual(info["width"], 32)
                self.assertEqual(info["height"], 24)
                self.assertTrue(info["url"].startswith("http://127.0.0.1:"))

                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                with opener.open(info["url"], timeout=5) as resp:
                    self.assertEqual(resp.status, 200)
                    self.assertEqual(resp.headers.get("Content-Type"), "image/png")
                    self.assertEqual(resp.headers.get("Access-Control-Allow-Origin"), "*")
                    body = resp.read()
                    self.assertTrue(body.startswith(b"\x89PNG"))

                # Wrong token must be rejected with 403
                bad_url = info["url"].replace(viewer._token, "wrong-token")
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    opener.open(bad_url, timeout=5)
                self.assertEqual(ctx.exception.code, 403)
        finally:
            viewer.shutdown()

    def test_flipbook_sequence_from_single_file(self) -> None:
        host = _FakeHostAPI()
        viewer = ViewerService(host)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                d = Path(tmp)
                for f in (10, 11, 12, 15):
                    _create_test_png(d / f"shot_{f:04d}.png")
                res = viewer.load_sequence(str(d / "shot_0012.png"))
                self.assertTrue(res["ok"])
                self.assertEqual(res["frame_start"], 10)
                self.assertEqual(res["frame_end"], 15)
                self.assertEqual(res["missing_frames"], [13, 14])
                self.assertEqual(res["initial_index"], 2)  # 10, 11, [12]
                self.assertEqual(len(res["slots"]), 6)
                self.assertFalse(res["slots"][3]["exists"])
        finally:
            viewer.shutdown()


class ConverterTests(unittest.TestCase):
    def test_palette_extraction(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "palette_test.png"
            img = Image.new("RGBA", (120, 60), (0, 0, 0, 0))
            px = img.load()
            blocks = [
                (230, 50, 50, 255),
                (50, 200, 90, 255),
                (40, 110, 240, 255),
                (245, 200, 40, 255),
                (170, 60, 220, 255),
                (30, 30, 35, 255),
            ]
            for i, col in enumerate(blocks):
                for y in range(10, 60):
                    for x in range(i * 20, (i + 1) * 20):
                        px[x, y] = col
            img.save(p)

            res = extract_color_palette(p, color_count=6)
            self.assertTrue(res["ok"])
            self.assertGreaterEqual(len(res["colors"]), 5)
            for c in res["colors"]:
                self.assertTrue(c["hex"].startswith("#"))
                self.assertEqual(len(c["rgb"]), 3)

    def test_batch_image_conversion_and_resize(self) -> None:
        host = _FakeHostAPI()
        conv = ConverterService(host)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                d = Path(tmp)
                src_png = d / "tex.png"
                src_exr = d / "hdr.exr"
                out_dir = d / "out"
                _create_test_png(src_png, size=(200, 100))
                _create_test_exr(src_exr, width=64, height=32)

                host.watch_done("converter_batch_done")
                res = conv.start_image_batch(
                    [str(src_png), str(src_exr)],
                    {
                        "output_format": "WEBP",
                        "quality": 85,
                        "resize_mode": "preset",
                        "resize_value": 512,
                        "output_mode": "custom_dir",
                        "output_dir": str(out_dir),
                        "suffix": "_512",
                    },
                )
                self.assertTrue(res["ok"])
                self.assertTrue(host.done_event.wait(timeout=15))

                done_payload = next(p for name, p in host.events if name == "converter_batch_done")
                self.assertTrue(done_payload["ok"])
                self.assertEqual(done_payload["completed"], 2)
                self.assertEqual(done_payload["failed"], 0)
                out_tex = out_dir / "tex_512.webp"
                out_hdr = out_dir / "hdr_512.webp"
                self.assertTrue(out_tex.is_file())
                self.assertTrue(out_hdr.is_file())
                with Image.open(out_tex) as im:
                    self.assertEqual(im.size, (512, 256))
        finally:
            conv.shutdown()

    def test_sequence_to_video_presets_and_audio_extract(self) -> None:
        host = _FakeHostAPI()
        conv = ConverterService(host)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                d = Path(tmp)
                seq_dir = d / "seq"
                seq_dir.mkdir()
                for f in range(1, 9):
                    _create_test_png(seq_dir / f"anim_{f:04d}.png", size=(64, 48), color=(f * 25, 100, 200, 255))

                out_dir = d / "exports"
                for preset, expected_ext in (
                    ("mp4_h264", ".mp4"),
                    ("prores_422_hq", ".mov"),
                    ("prores_4444", ".mov"),
                    ("webm_vp9", ".webm"),
                    ("gif", ".gif"),
                ):
                    host.events.clear()
                    host.watch_done("converter_video_done")
                    res = conv.start_video_job(
                        {
                            "source_path": str(seq_dir),
                            "preset": preset,
                            "fps": 24,
                            "crf": 22,
                            "gif_fps": 12,
                            "gif_width": 64,
                            "output_dir": str(out_dir),
                            "output_name": f"test_{preset}",
                        }
                    )
                    self.assertTrue(res["ok"], f"Failed to start {preset}: {res}")
                    self.assertTrue(host.done_event.wait(timeout=30), f"Timeout on {preset}")
                    done_payload = next(p for name, p in host.events if name == "converter_video_done")
                    self.assertTrue(done_payload.get("ok"), f"Failed {preset}: {done_payload}")
                    out_p = Path(done_payload["output_path"])
                    self.assertEqual(out_p.suffix.lower(), expected_ext)
                    self.assertGreater(out_p.stat().st_size, 100)

                # Test target-size H.264 mode
                host.events.clear()
                host.watch_done("converter_video_done")
                res = conv.start_video_job(
                    {
                        "source_path": str(seq_dir),
                        "preset": "mp4_h264",
                        "fps": 24,
                        "use_target_size": True,
                        "target_size_mb": 2,
                        "output_dir": str(out_dir),
                        "output_name": "test_target_mb",
                    }
                )
                self.assertTrue(res["ok"])
                self.assertTrue(host.done_event.wait(timeout=20))
                done_payload = next(p for name, p in host.events if name == "converter_video_done")
                self.assertTrue(done_payload.get("ok"), f"Target size failed: {done_payload}")

                # Test audio extraction (WAV & MP3) from synthetic video
                vid_path = d / "sample_with_audio.mp4"
                _create_test_video_with_audio(vid_path)
                vid_info = conv.inspect_video_source(str(vid_path))
                self.assertTrue(vid_info["ok"])
                self.assertEqual(vid_info["source_type"], "video")
                self.assertTrue(vid_info["has_audio"])

                for apreset, aext in (("audio_wav", ".wav"), ("audio_mp3", ".mp3")):
                    host.events.clear()
                    host.watch_done("converter_video_done")
                    res = conv.start_video_job(
                        {
                            "source_path": str(vid_path),
                            "preset": apreset,
                            "output_dir": str(out_dir),
                            "output_name": f"out_{apreset}",
                        }
                    )
                    self.assertTrue(res["ok"])
                    self.assertTrue(host.done_event.wait(timeout=20))
                    done_payload = next(p for name, p in host.events if name == "converter_video_done")
                    self.assertTrue(done_payload.get("ok"), f"Audio {apreset} failed: {done_payload}")
                    self.assertTrue(done_payload.get("is_audio"))
                    self.assertEqual(Path(done_payload["output_path"]).suffix.lower(), aext)
                    self.assertGreater(Path(done_payload["output_path"]).stat().st_size, 500)
        finally:
            conv.shutdown()

    def test_remove_background_pipeline_with_mock_onnx(self) -> None:
        host = _FakeHostAPI()
        conv = ConverterService(host)

        class _FakeSession:
            def run(self, _out, feed: dict[str, np.ndarray]):
                inp = next(iter(feed.values()))
                self.last_shape = inp.shape
                # Return a center foreground mask (1, 1, 320, 320)
                mask = np.zeros((1, 1, 320, 320), dtype=np.float32)
                mask[:, :, 80:240, 80:240] = 1.0
                return [mask]

        fake = _FakeSession()
        conv._ort_session = fake
        conv._ort_input_name = "input.1"
        try:
            src = Image.new("RGB", (100, 80), (120, 180, 240))
            out = conv.remove_background_pil(src)
            self.assertEqual(fake.last_shape, (1, 3, 320, 320))
            self.assertEqual(out.mode, "RGBA")
            self.assertEqual(out.size, (100, 80))
            self.assertEqual(out.getpixel((2, 2))[3], 0)
            self.assertEqual(out.getpixel((50, 40))[3], 255)
        finally:
            conv.shutdown()

    def test_drag_and_drop_context_routing(self) -> None:
        from app.api import MultiToolAPI

        # Lightweight harness without touching user files on disk
        class _DummyAPI:
            handle_dropped_paths = MultiToolAPI.handle_dropped_paths

            def __init__(self, active_tool: str) -> None:
                self.active_tool = active_tool
                self.events: list[tuple[str, dict[str, Any]]] = []
                self.loaded_blends: list[str] = []
                self.transcribed: list[str] = []

            def get_settings_snapshot(self) -> dict[str, Any]:
                return {"active_tool": self.active_tool}

            def _emit(self, name: str, payload: dict[str, Any], target: str = "main") -> None:
                self.events.append((name, payload))

            def load_blend_project(self, path: str) -> dict[str, Any]:
                self.loaded_blends.append(path)
                return {"ok": True}

            def transcribe_file_path(self, path: str) -> dict[str, Any]:
                self.transcribed.append(path)
                return {"ok": True}

        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            img1 = d / "a.png"
            img2 = d / "b.png"
            vid = d / "clip.mp4"
            blend = d / "scene.blend"
            _create_test_png(img1)
            _create_test_png(img2)
            vid.write_bytes(b"fake")
            blend.write_bytes(b"fake")

            # On converter tab: images -> converter_images, video -> converter_video
            api_conv = _DummyAPI("converter")
            r1 = api_conv.handle_dropped_paths([str(img1), str(img2)])
            self.assertEqual(r1.get("routed"), "converter_images")
            r2 = api_conv.handle_dropped_paths([str(vid)])
            self.assertEqual(r2.get("routed"), "converter_video")

            # On viewer tab: folder -> viewer_folder, 2 images -> viewer_images
            api_view = _DummyAPI("viewer")
            r3 = api_view.handle_dropped_paths([str(d)])
            self.assertEqual(r3.get("routed"), "viewer_folder")
            r4 = api_view.handle_dropped_paths([str(img1), str(img2)])
            self.assertEqual(r4.get("routed"), "viewer_images")

            # On render tab: .blend -> render, video -> transcriber (preserved)
            api_rend = _DummyAPI("render")
            api_rend.handle_dropped_paths([str(blend)])
            self.assertEqual(api_rend.loaded_blends, [str(blend)])
            api_rend.handle_dropped_paths([str(vid)])
            self.assertEqual(api_rend.transcribed, [str(vid)])


            # Converter tab: audio routes to converter_audio
            aud_file = d / "voice.mp3"
            aud_file.write_bytes(b"mp3")
            api_conv_aud = _DummyAPI("converter")
            r6 = api_conv_aud.handle_dropped_paths([str(aud_file)])
            self.assertTrue(r6["ok"])
            self.assertEqual(r6["routed"], "converter_audio")

    def test_p0_1_webm_alpha_roundtrip_and_new_formats(self) -> None:
        host = _FakeHostAPI()
        conv = ConverterService(host)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                d = Path(tmp)
                # 1. Alpha transparency roundtrip: transparent corner, opaque center
                seq_dir = d / "alpha_seq"
                seq_dir.mkdir()
                for f in range(1, 5):
                    im = Image.new("RGBA", (64, 48), (0, 0, 0, 0))
                    for y in range(12, 36):
                        for x in range(16, 48):
                            im.putpixel((x, y), (40, 180, 250, 255))
                    im.save(seq_dir / f"a_{f:04d}.png")

                out_dir = d / "out"
                host.events.clear()
                host.watch_done("converter_video_done")
                res = conv.start_video_job(
                    {
                        "source_path": str(seq_dir),
                        "preset": "webm_vp9",
                        "fps": 24,
                        "output_dir": str(out_dir),
                        "output_name": "alpha_test",
                    }
                )
                self.assertTrue(res["ok"])
                self.assertTrue(host.done_event.wait(timeout=25))
                done_p = next(p for name, p in host.events if name == "converter_video_done")
                self.assertTrue(done_p.get("ok"), done_p)

                # Decode via _FrameSourceIterator (uses libvpx-vp9 + RGBA ndarray) and check alpha is preserved
                from app.services.converter_service import _FrameSourceIterator

                out_webm = Path(done_p["output_path"])
                it = _FrameSourceIterator(out_webm, "video", "reinhard")
                try:
                    decoded_img = next(it).convert("RGBA")
                finally:
                    it.close()
                self.assertIsNotNone(decoded_img)
                self.assertLess(decoded_img.getpixel((2, 2))[3], 15)
                self.assertGreater(decoded_img.getpixel((32, 24))[3], 240)

                # 2. Expanded image formats (AVIF, ICO, TGA, DDS, QOI, PDF, GIF)
                src_png = d / "icon_src.png"
                _create_test_png(src_png, size=(64, 48), color=(60, 140, 220, 255))
                for fmt, ext in (
                    ("AVIF", ".avif"),
                    ("ICO", ".ico"),
                    ("TGA", ".tga"),
                    ("DDS", ".dds"),
                    ("QOI", ".qoi"),
                    ("PDF", ".pdf"),
                    ("GIF", ".gif"),
                ):
                    host.events.clear()
                    host.watch_done("converter_batch_done")
                    r_img = conv.start_image_batch(
                        [str(src_png)],
                        {
                            "output_format": fmt,
                            "quality": 80,
                            "output_mode": "custom_dir",
                            "output_dir": str(out_dir),
                            "suffix": f"_{fmt.lower()}",
                        },
                    )
                    self.assertTrue(r_img["ok"], f"start failed for {fmt}: {r_img}")
                    self.assertTrue(host.done_event.wait(timeout=15), f"timeout for {fmt}")
                    dp = next(p for name, p in host.events if name == "converter_batch_done")
                    self.assertTrue(dp.get("ok"), f"batch failed for {fmt}: {dp}")
                    expected_file = out_dir / f"icon_src_{fmt.lower()}{ext}"
                    self.assertTrue(expected_file.is_file(), f"missing {expected_file}")
                    self.assertGreater(expected_file.stat().st_size, 50)

                # 3. Animated WebP & MKV H.264
                for preset, ext in (("webp_anim", ".webp"), ("mkv_h264", ".mkv")):
                    host.events.clear()
                    host.watch_done("converter_video_done")
                    rv = conv.start_video_job(
                        {
                            "source_path": str(seq_dir),
                            "preset": preset,
                            "fps": 24,
                            "gif_fps": 12,
                            "gif_width": 64,
                            "output_dir": str(out_dir),
                            "output_name": f"v_{preset}",
                        }
                    )
                    self.assertTrue(rv["ok"])
                    self.assertTrue(host.done_event.wait(timeout=25))
                    dp = next(p for name, p in host.events if name == "converter_video_done")
                    self.assertTrue(dp.get("ok"), f"{preset} failed: {dp}")
                    self.assertEqual(Path(dp["output_path"]).suffix.lower(), ext)

                # 4. Batch audio conversion (WAV -> MP3, FLAC, M4A, OGG, OPUS)
                src_vid = d / "aud_src.mp4"
                _create_test_video_with_audio(src_vid, frames=12)
                for afmt, aext in (
                    ("mp3", ".mp3"),
                    ("flac", ".flac"),
                    ("m4a", ".m4a"),
                    ("ogg", ".ogg"),
                    ("opus", ".opus"),
                ):
                    host.events.clear()
                    host.watch_done("converter_audio_done")
                    ra = conv.start_audio_batch(
                        [str(src_vid)],
                        {
                            "output_format": afmt,
                            "bitrate_k": 128,
                            "output_mode": "custom_dir",
                            "output_dir": str(out_dir),
                            "suffix": f"_{afmt}",
                        },
                    )
                    self.assertTrue(ra["ok"], f"audio start failed for {afmt}: {ra}")
                    self.assertTrue(host.done_event.wait(timeout=20), f"audio timeout for {afmt}")
                    dp = next(p for name, p in host.events if name == "converter_audio_done")
                    self.assertTrue(dp.get("ok"), f"audio batch failed for {afmt}: {dp}")
                    self.assertTrue((out_dir / f"aud_src_{afmt}{aext}").is_file())
        finally:
            conv.shutdown()

    def test_viewer_http_allowlist_range_and_video_frame(self) -> None:
        host = _FakeHostAPI()
        viewer = ViewerService(host)
        try:
            # P1-38: token must NOT be leaked by get_server_info()
            info = viewer.get_server_info()
            self.assertNotIn("token", info)
            port = info["port"]
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

            with tempfile.TemporaryDirectory() as tmp:
                d = Path(tmp)
                allowed_png = d / "allowed.png"
                secret_png = d / "secret.png"
                _create_test_png(allowed_png)
                _create_test_png(secret_png)

                # Unallowed path must return 403 even with valid token
                bad_url = (
                    f"http://127.0.0.1:{port}/img"
                    f"?path={urllib.parse.quote(str(secret_png))}&token={viewer._token}"
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    opener.open(bad_url, timeout=5)
                self.assertEqual(ctx.exception.code, 403)

                # UNC path must return 403
                unc_url = (
                    f"http://127.0.0.1:{port}/img"
                    f"?path={urllib.parse.quote(r'\\server\share\x.png')}&token={viewer._token}"
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx_unc:
                    opener.open(unc_url, timeout=5)
                self.assertEqual(ctx_unc.exception.code, 403)

                # Allowed path returns 200
                insp = viewer.inspect_image(str(allowed_png))
                self.assertTrue(insp["ok"])
                with opener.open(insp["url"], timeout=5) as resp:
                    self.assertEqual(resp.status, 200)

                # /media HTTP Range (206) and /video_frame PNG thumbnail
                vid_path = d / "clip.mp4"
                _create_test_video_with_audio(vid_path, frames=8)
                media_url = viewer.build_media_url(vid_path)
                req = urllib.request.Request(media_url, headers={"Range": "bytes=0-99"})
                with opener.open(req, timeout=5) as resp:
                    self.assertEqual(resp.status, 206)
                    self.assertEqual(len(resp.read()), 100)
                    self.assertIn("bytes 0-99/", resp.headers.get("Content-Range", ""))

                frame_url = viewer.build_video_frame_url(vid_path, max_side=320)
                with opener.open(frame_url, timeout=5) as resp:
                    self.assertEqual(resp.status, 200)
                    self.assertIn("image/png", resp.headers.get("Content-Type", ""))
                    png_bytes = resp.read()
                    self.assertTrue(png_bytes.startswith(b"\x89PNG"))
        finally:
            viewer.shutdown()


if __name__ == "__main__":
    unittest.main(verbosity=2)
