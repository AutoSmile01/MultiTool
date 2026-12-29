from __future__ import annotations

import io
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

import numpy as np
from PIL import Image

from app.api import JSBridgeFacade, MultiToolAPI
from app.hotkey_manager import HotkeyManager, _parse_win32_combo, combos_collide, normalize_combo
from app.render_domain import sanitize_settings_patch
from app.services.transcriber_service import MEDIA_EXTENSIONS, TranscriberService
from app.services.face_restorer import (
    FACE_DETECTOR_META,
    FACE_RESTORE_MODELS,
    FFHQ_512_TEMPLATE,
    FaceRestorer,
    estimate_similarity_2d,
    make_soft_face_mask,
)
from app.services.upscaler_service import (
    UPSCALE_MODELS,
    UpscalerService,
    clean_transparent_rgb_edges,
    compute_upscale_target_size,
    make_tile_weight_mask,
    upscale_rgb_tiled,
)
from app.telegram_bot import (
    TelegramRemoteBot,
    parse_upscale_caption_modifiers,
    parse_whisper_caption_modifiers,
)
from app.system_utils import build_autostart_command
from app.telegram_notifier import (
    MAX_TG_DOWNLOAD_BYTES,
    download_telegram_file,
    split_telegram_chunks,
)


class DictationTestsF01(unittest.TestCase):
    def test_combo_parsing_and_collision(self) -> None:
        self.assertIsNotNone(_parse_win32_combo("ctrl+alt+space"))
        self.assertIsNotNone(_parse_win32_combo("Ctrl + Alt + Space"))
        self.assertTrue(combos_collide("ctrl+alt+r", "CTRL + ALT + к"))  # Cyrillic 'к' == Latin 'r'
        self.assertTrue(combos_collide("ctrl+alt+space", "alt+ctrl+space"))
        self.assertFalse(combos_collide("ctrl+alt+r", "ctrl+alt+space"))
        self.assertEqual(normalize_combo("ctrl+shift+f12"), normalize_combo("SHIFT+CTRL+F12"))

    def test_hotkey_manager_rejects_colliding_combos(self) -> None:
        mgr = HotkeyManager(lambda: None, dictation_callback=lambda: None)
        res = mgr.configure_all(
            record_enabled=True,
            record_combo="ctrl+alt+r",
            dictation_enabled=True,
            dictation_combo="Ctrl+Alt+R",
        )
        self.assertFalse(res["ok"])
        self.assertTrue(res.get("collision"))
        mgr.stop()

    def test_sanitize_dictation_settings(self) -> None:
        clean = sanitize_settings_patch(
            {
                "dictation_enabled": True,
                "dictation_hotkey": "  ctrl+alt+space  ",
                "dictation_sound_feedback": False,
                "dictation_restore_clipboard": True,
                "dictation_trailing_space": True,
                "dictation_save_to_history": False,
                "dictation_hud_position": "top",
            }
        )
        self.assertTrue(clean["dictation_enabled"])
        self.assertEqual(clean["dictation_hotkey"], "ctrl+alt+space")
        self.assertFalse(clean["dictation_sound_feedback"])
        self.assertTrue(clean["dictation_trailing_space"])
        self.assertEqual(clean["dictation_hud_position"], "top")

        bad = sanitize_settings_patch({"dictation_hud_position": "invalid_pos"})
        self.assertNotIn("dictation_hud_position", bad)

    def test_clean_dictation_text_replacements_and_trailing_space(self) -> None:
        rules = [{"find": "блендер", "replace": "Blender"}]
        cleaned = TranscriberService.clean_dictation_text(
            "  привет   блендер  ",
            rules,
            replacements_enabled=True,
            trailing_space=True,
        )
        self.assertEqual(cleaned, "привет Blender ")
        self.assertEqual(
            TranscriberService.clean_dictation_text("   ", rules, trailing_space=True),
            "",
        )


class TelegramWhisperTestsF02(unittest.TestCase):
    def test_oga_extension_supported_and_tg_cleanup(self) -> None:
        self.assertIn(".oga", MEDIA_EXTENSIONS)
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            f1 = tmp_dir / "tg_abc123.ogg"
            f2 = tmp_dir / "rec_20260101.wav"
            f3 = tmp_dir / "keep_me.txt"
            f1.write_bytes(b"123")
            f2.write_bytes(b"456")
            f3.write_bytes(b"789")
            with patch("app.services.transcriber_service.RECORDINGS_DIR", tmp_dir):
                removed = TranscriberService._cleanup_old_temp_recordings(max_age_sec=0.0)
            self.assertEqual(removed, 2)
            self.assertFalse(f1.exists())
            self.assertFalse(f2.exists())
            self.assertTrue(f3.exists())

    def test_split_telegram_chunks_plain_and_html(self) -> None:
        long_text = "\n".join(f"Строка номер {i} с текстом." for i in range(60))
        chunks = split_telegram_chunks(long_text, limit=300)
        self.assertGreater(len(chunks), 2)
        for ch in chunks:
            self.assertLessEqual(len(ch), 300)

        html_text = "<b>" + ("word " * 120) + "</b>"
        html_chunks = split_telegram_chunks(html_text, limit=200, parse_mode="HTML")
        self.assertGreater(len(html_chunks), 2)
        for ch in html_chunks:
            self.assertEqual(ch.count("<b>"), ch.count("</b>"))

    def test_download_telegram_file_enforces_limit_and_sanitizes_token(self) -> None:
        fake_token = "123456789:SECRET_TOKEN_ABC123"

        class _OversizeResp:
            headers = {"Content-Length": str(MAX_TG_DOWNLOAD_BYTES + 1024)}

            def __enter__(self) -> "_OversizeResp":
                return self

            def __exit__(self, *_a: Any) -> None:
                return None

            def read(self, _n: int = 65536) -> bytes:
                return b""

        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "voice.ogg"
            with patch("urllib.request.urlopen", return_value=_OversizeResp()):
                res = download_telegram_file(fake_token, "voice/file_1.ogg", dest)
            self.assertFalse(res["ok"])
            self.assertNotIn(fake_token, res["error"])
            self.assertFalse(dest.exists())

            def _boom(*_a: Any, **_kw: Any) -> Any:
                raise RuntimeError(f"Connection failed for https://api.telegram.org/file/bot{fake_token}/x")

            with patch("urllib.request.urlopen", side_effect=_boom):
                res_err = download_telegram_file(fake_token, "voice/file_1.ogg", dest)
            self.assertFalse(res_err["ok"])
            self.assertNotIn(fake_token, res_err["error"])
            self.assertIn("bot<TOKEN>", res_err["error"])

    def test_caption_modifiers_and_chat_id_filter(self) -> None:
        self.assertEqual(
            parse_whisper_caption_modifiers("en srt speakers"),
            {"language": "en", "reply_mode": "srt", "diarize": True},
        )
        self.assertEqual(
            parse_whisper_caption_modifiers("ru"),
            {"language": "ru", "reply_mode": None, "diarize": None},
        )
        self.assertEqual(
            parse_whisper_caption_modifiers(""),
            {"language": None, "reply_mode": None, "diarize": None},
        )

        # Unauthorized chat_id must be ignored before media handler runs
        class _DummyAPI:
            def get_settings_snapshot(self) -> dict[str, Any]:
                return {}

        bot = TelegramRemoteBot(_DummyAPI())
        with patch.object(bot, "_handle_media_message") as mock_media:
            bot._handle_update(
                "tok",
                "111111",
                {"message": {"chat": {"id": 999999}, "date": 9999999999, "voice": {"file_id": "abc"}}},
            )
            mock_media.assert_not_called()

    def test_sanitize_tg_whisper_settings(self) -> None:
        clean = sanitize_settings_patch(
            {
                "tg_whisper_enabled": False,
                "tg_whisper_diarize": True,
                "tg_whisper_save_history": False,
                "tg_whisper_reply_mode": "srt",
                "tg_whisper_during_render": "defer",
            }
        )
        self.assertFalse(clean["tg_whisper_enabled"])
        self.assertTrue(clean["tg_whisper_diarize"])
        self.assertEqual(clean["tg_whisper_reply_mode"], "srt")
        self.assertEqual(clean["tg_whisper_during_render"], "defer")


class UpscalerTestsF03(unittest.TestCase):
    def test_tiled_upscale_zero_seam_error(self) -> None:
        # Smooth linear gradient upscaled with deterministic 2x nearest-neighbor mock
        h, w = 96, 112
        yy = np.linspace(0.0, 1.0, h, dtype=np.float32)[:, None]
        xx = np.linspace(0.0, 1.0, w, dtype=np.float32)[None, :]
        img = np.stack([xx.repeat(h, axis=0), yy.repeat(w, axis=1), np.full((h, w), 0.5, dtype=np.float32)], axis=-1)

        def _mock_2x(tile: np.ndarray) -> np.ndarray:
            return np.repeat(np.repeat(tile, 2, axis=0), 2, axis=1)

        expected = _mock_2x(img)
        tiled_calls: list[tuple[int, int]] = []
        actual = upscale_rgb_tiled(
            img,
            _mock_2x,
            scale=2,
            tile_size=64,
            overlap=12,
            seamless=False,
            on_tile_progress=lambda d, t: tiled_calls.append((d, t)),
        )
        self.assertEqual(actual.shape, expected.shape)
        self.assertGreater(len(tiled_calls), 1)
        self.assertLess(float(np.max(np.abs(actual - expected))), 1e-5)

    def test_seamless_wrap_mode_preserves_periodic_edges(self) -> None:
        # Periodic 2D cosine wave: wrapped blur-like kernel must produce identical left/right and top/bottom edges
        size = 64
        t = np.linspace(0, 2 * np.pi, size, endpoint=False, dtype=np.float32)
        wave = (0.5 + 0.4 * np.cos(t)[:, None] * np.cos(t)[None, :]).astype(np.float32)
        img = np.stack([wave, wave, wave], axis=-1)

        def _mock_2x_avg(tile: np.ndarray) -> np.ndarray:
            # 3x3 box average inside tile (would create border discontinuity without wrap padding!)
            pad = np.pad(tile, ((1, 1), (1, 1), (0, 0)), mode="constant", constant_values=0.0)
            avg = (
                pad[:-2, :-2] + pad[:-2, 1:-1] + pad[:-2, 2:]
                + pad[1:-1, :-2] + pad[1:-1, 1:-1] + pad[1:-1, 2:]
                + pad[2:, :-2] + pad[2:, 1:-1] + pad[2:, 2:]
            ) / 9.0
            return np.repeat(np.repeat(avg, 2, axis=0), 2, axis=1)

        out = upscale_rgb_tiled(img, _mock_2x_avg, scale=2, tile_size=128, overlap=16, seamless=True)
        self.assertEqual(out.shape, (size * 2, size * 2, 3))
        # Opposite borders should match smoothly (no zero-padding darkening at edges)
        self.assertLess(float(np.max(np.abs(out[0, :, :] - out[-1, :, :]))), 0.05)
        self.assertLess(float(np.max(np.abs(out[:, 0, :] - out[:, -1, :]))), 0.05)

    def test_alpha_edge_cleanup_and_target_size(self) -> None:
        rgb = np.zeros((16, 16, 3), dtype=np.float32)
        alpha = np.zeros((16, 16), dtype=np.uint8)
        rgb[4:12, 4:12] = [1.0, 0.5, 0.25]
        alpha[4:12, 4:12] = 255
        cleaned = clean_transparent_rgb_edges(rgb, alpha, iterations=3)
        # Adjacent transparent pixel (3, 5) should inherit opaque neighbor color instead of black
        self.assertGreater(float(cleaned[3, 5, 0]), 0.9)

        self.assertEqual(compute_upscale_target_size(512, 256, scale_mode="4x"), (2048, 1024))
        self.assertEqual(compute_upscale_target_size(512, 256, scale_mode="2x"), (1024, 512))
        self.assertEqual(compute_upscale_target_size(1920, 1080, scale_mode="exact", exact_side=3840), (3840, 2160))

    def test_upscaler_settings_dnd_and_js_facade_whitelist(self) -> None:
        self.assertEqual(sanitize_settings_patch({"active_tool": "upscaler"})["active_tool"], "upscaler")
        self.assertGreaterEqual(len(UPSCALE_MODELS), 3)
        for m in UPSCALE_MODELS:
            self.assertEqual(len(m["sha256"]), 64)

        # Verify JSBridgeFacade exposes all upscaler_* methods
        class _StubAPI:
            pass

        stub = _StubAPI()
        required = (
            "upscaler_get_models_status",
            "upscaler_download_model",
            "upscaler_cancel_model_download",
            "upscaler_delete_model",
            "upscaler_pick_images",
            "upscaler_pick_folder",
            "upscaler_inspect_images",
            "upscaler_pick_output_dir",
            "upscaler_start_batch",
            "upscaler_cancel_batch",
            "upscaler_save_result",
            "upscaler_save_all_results",
            "upscaler_clear_staged",
        )
        for name in required:
            setattr(stub, name, lambda *_a, **_kw: {"ok": True})
        facade = JSBridgeFacade(stub)  # type: ignore[arg-type]
        for name in required:
            self.assertTrue(callable(getattr(facade, name, None)), f"Missing {name} on JSBridgeFacade")

        # Verify DnD routing when active_tool == "upscaler"
        with tempfile.TemporaryDirectory() as tmp:
            img_path = Path(tmp) / "tex.png"
            Image.new("RGB", (16, 16), (100, 120, 140)).save(img_path, format="PNG")
            emitted: list[tuple[str, dict[str, Any]]] = []
            api_stub = MultiToolAPI.__new__(MultiToolAPI)
            api_stub.get_settings_snapshot = lambda: {"active_tool": "upscaler"}  # type: ignore[assignment]
            api_stub._emit = lambda ev, pl, target="main": emitted.append((ev, pl))  # type: ignore[assignment]
            api_stub._upscaler = type("_U", (), {"is_busy": lambda self: False})()  # type: ignore[assignment]
            res = api_stub.handle_dropped_paths([str(img_path)])
            self.assertTrue(res["ok"])
            self.assertEqual(res["routed"], "upscaler_images")
            self.assertEqual(emitted[0][0], "upscaler_files_dropped")

    def test_inspect_images_and_folder_png_jpeg(self) -> None:
        class _DummyViewer:
            def build_image_url(self, p: Path, *, max_side: int = 0) -> str:
                return f"http://127.0.0.1/img?path={p.name}&max_side={max_side}"

        class _DummyHost:
            _viewer = _DummyViewer()

        svc = UpscalerService(_DummyHost())
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            png_path = tmp_dir / "sample.png"
            jpg_path = tmp_dir / "photo.jpg"
            broken_png = tmp_dir / "broken.png"
            txt_path = tmp_dir / "notes.txt"

            Image.new("RGBA", (64, 48), (10, 20, 30, 128)).save(png_path, format="PNG")
            Image.new("RGB", (80, 40), (200, 150, 100)).save(jpg_path, format="JPEG")
            broken_png.write_bytes(b"not a real png")
            txt_path.write_text("ignore me", encoding="utf-8")

            res = svc.inspect_images([str(png_path), str(jpg_path), str(broken_png), str(txt_path)])
            self.assertTrue(res["ok"])
            self.assertEqual(len(res["items"]), 2)
            by_name = {it["name"]: it for it in res["items"]}
            self.assertEqual(by_name["sample.png"]["width"], 64)
            self.assertEqual(by_name["sample.png"]["height"], 48)
            self.assertTrue(by_name["sample.png"]["has_alpha"])
            self.assertEqual(by_name["photo.jpg"]["width"], 80)
            self.assertEqual(by_name["photo.jpg"]["height"], 40)
            self.assertFalse(by_name["photo.jpg"]["has_alpha"])

            folder_res = svc.inspect_folder(str(tmp_dir))
            self.assertTrue(folder_res["ok"])
            self.assertEqual(len(folder_res["items"]), 2)

            empty_res = svc.inspect_images([str(broken_png), str(txt_path)])
            self.assertFalse(empty_res["ok"])

    def test_face_restorer_similarity_mask_and_roi_blend(self) -> None:
        # 1. Verify catalog SHA-256 and counts
        self.assertGreaterEqual(len(UPSCALE_MODELS), 3)
        self.assertEqual(len(FACE_RESTORE_MODELS), 2)
        self.assertEqual(len(FACE_DETECTOR_META["sha256"]), 64)
        for fm in FACE_RESTORE_MODELS:
            self.assertEqual(len(fm["sha256"]), 64)

        # 2. Verify 2D similarity transform recovers exact rotation + scale + translation
        theta = 0.25
        sc = 2.5
        tx, ty = 35.0, -18.0
        true_m = np.array(
            [
                [sc * np.cos(theta), -sc * np.sin(theta), tx],
                [sc * np.sin(theta), sc * np.cos(theta), ty],
                [0.0, 0.0, 1.0],
            ],
            dtype=np.float64,
        )
        src_pts = FFHQ_512_TEMPLATE * 0.25
        dst_pts = (true_m[:2, :2] @ src_pts.T).T + true_m[:2, 2]
        est = estimate_similarity_2d(src_pts, dst_pts)
        self.assertLess(float(np.max(np.abs(est - true_m))), 1e-6)

        # 3. Verify soft face mask is 0 at corners and 255 at center
        mask = np.asarray(make_soft_face_mask(512, border=56), dtype=np.uint8)
        self.assertEqual(mask.shape, (512, 512))
        self.assertEqual(int(mask[0, 0]), 0)
        self.assertEqual(int(mask[511, 511]), 0)
        self.assertGreaterEqual(int(mask[256, 256]), 250)

        # 4. Verify ROI paste-back in FaceRestorer.restore_faces on a 4x upscaled canvas
        with tempfile.TemporaryDirectory() as tmp:
            fr = FaceRestorer(Path(tmp))
            src_img = Image.new("RGB", (200, 160), (20, 20, 20))
            up_img = Image.new("RGB", (800, 640), (20, 20, 20))
            fake_kps = FFHQ_512_TEMPLATE * 0.2 + np.array([40.0, 20.0])

            class _FakeRestorerSession:
                def run(self, _outs: Any, feed: dict[str, Any]) -> list[np.ndarray]:
                    # Return solid warm skin tone in [-1, 1] space
                    out = np.empty((1, 3, 512, 512), dtype=np.float32)
                    out[:, 0, :, :] = 0.8   # R ~ 230
                    out[:, 1, :, :] = 0.2   # G ~ 153
                    out[:, 2, :, :] = -0.2  # B ~ 102
                    self.last_feed = feed
                    return [out]

            fake_sess = _FakeRestorerSession()
            with patch.object(
                fr,
                "detect_faces",
                return_value=[{"score": 0.95, "bbox": np.array([50.0, 30.0, 140.0, 130.0]), "kps": fake_kps}],
            ), patch.object(fr, "_ensure_restorer", return_value=fake_sess):
                blended, count = fr.restore_faces(
                    src_img,
                    up_img,
                    model_id="codeformer",
                    fidelity=0.6,
                    strength=1.0,
                    providers=["CPUExecutionProvider"],
                    resolved_dev="cpu",
                )
            self.assertEqual(count, 1)
            self.assertEqual(blended.size, (800, 640))
            self.assertEqual(fake_sess.last_feed["weight"].dtype, np.float64)
            arr = np.asarray(blended)
            # Center of the mapped face in 4x space (~(91*4, 82*4) = (364, 328)) should have warm skin color
            self.assertGreater(int(arr[328, 364, 0]), 200)
            # Far corner must stay untouched background (20, 20, 20)
            self.assertEqual(tuple(int(v) for v in arr[10, 10]), (20, 20, 20))

    def test_manual_download_mode_staging_and_saving(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            preview_dir = tmp_dir / "preview_cache"
            preview_dir.mkdir(parents=True, exist_ok=True)
            out_dir = tmp_dir / "exports"
            src_dir = tmp_dir / "sources"
            src_dir.mkdir(parents=True, exist_ok=True)

            class _DummyHost:
                _viewer = None

            with patch("app.services.upscaler_service.UPSCALE_PREVIEW_DIR", preview_dir):
                svc = UpscalerService(_DummyHost())

                staged_a = preview_dir / "up_1_render_4x.png"
                staged_b = preview_dir / "up_2_render_4x.png"
                Image.new("RGBA", (32, 24), (50, 100, 200, 255)).save(staged_a, format="PNG")
                Image.new("RGB", (32, 24), (200, 80, 60)).save(staged_b, format="PNG")

                svc._staged_files[svc._norm_key(staged_a)] = {
                    "path": str(staged_a.resolve()),
                    "src_path": str((src_dir / "render.png").resolve()),
                    "suggested_name": "render_4x.png",
                    "default_dir": str(src_dir),
                    "format": "PNG",
                    "ext": ".png",
                    "quality": 92,
                }
                svc._staged_files[svc._norm_key(staged_b)] = {
                    "path": str(staged_b.resolve()),
                    "src_path": str((src_dir / "render2.png").resolve()),
                    "suggested_name": "render_4x.png",
                    "default_dir": str(src_dir),
                    "format": "PNG",
                    "ext": ".png",
                    "quality": 92,
                }

                # 1. Unknown/unregistered path must be rejected
                unreg = tmp_dir / "secret.png"
                Image.new("RGB", (8, 8), (1, 2, 3)).save(unreg, format="PNG")
                bad = svc.save_staged_to_path(str(unreg), str(out_dir / "nope.png"))
                self.assertFalse(bad["ok"])

                # 2. Direct single-file save (same format)
                dest_png = out_dir / "custom_name.png"
                res_png = svc.save_staged_to_path(str(staged_a), str(dest_png))
                self.assertTrue(res_png["ok"])
                self.assertTrue(dest_png.is_file())
                self.assertEqual(res_png["saved_dir"], str(out_dir))

                # 3. Single-file save with format re-encode (.jpg)
                dest_jpg = out_dir / "converted.jpg"
                res_jpg = svc.save_staged_to_path(str(staged_a), str(dest_jpg))
                self.assertTrue(res_jpg["ok"])
                self.assertTrue(dest_jpg.is_file())
                with Image.open(dest_jpg) as check_im:
                    self.assertEqual(check_im.format, "JPEG")

                # 4. Save-all handles colliding suggested_names cleanly (_2 suffix)
                batch_dir = tmp_dir / "batch_saved"
                res_all = svc.save_all_staged_to_dir([str(staged_a), str(staged_b)], str(batch_dir))
                self.assertTrue(res_all["ok"])
                self.assertEqual(res_all["saved_count"], 2)
                self.assertTrue((batch_dir / "render_4x.png").is_file())
                self.assertTrue((batch_dir / "render_4x_2.png").is_file())

                # 5. Clear staged removes temp files from disk
                clr = svc.clear_staged([str(staged_a)])
                self.assertTrue(clr["ok"])
                self.assertEqual(clr["removed"], 1)
                self.assertFalse(staged_a.exists())
                self.assertTrue(staged_b.exists())

                clr_all = svc.clear_staged(None)
                self.assertTrue(clr_all["ok"])
                self.assertEqual(clr_all["removed"], 1)
                self.assertFalse(staged_b.exists())


class TelegramUpscaleAndAutostartTests(unittest.TestCase):
    def test_parse_upscale_caption_modifiers_and_settings(self) -> None:
        self.assertEqual(
            parse_upscale_caption_modifiers("2x ultra jpg face seamless"),
            {
                "scale_mode": "2x",
                "model_id": "4x_ultrasharp",
                "out_format": "JPEG",
                "face_restore": "auto",
                "seamless": True,
            },
        )
        self.assertEqual(
            parse_upscale_caption_modifiers("4х арт webp codeformer"),
            {
                "scale_mode": "4x",
                "model_id": "realesrgan_x4_anime",
                "out_format": "WEBP",
                "face_restore": "codeformer",
                "seamless": False,
            },
        )
        clean = sanitize_settings_patch(
            {
                "tg_upscale_enabled": False,
                "tg_upscale_model": "4x_ultrasharp",
                "tg_upscale_scale": "2x",
                "tg_upscale_format": "jpg",
                "tg_upscale_face_restore": "gfpgan_v14",
                "tg_upscale_during_render": "defer",
            }
        )
        self.assertFalse(clean["tg_upscale_enabled"])
        self.assertEqual(clean["tg_upscale_model"], "4x_ultrasharp")
        self.assertEqual(clean["tg_upscale_scale"], "2x")
        self.assertEqual(clean["tg_upscale_format"], "JPEG")
        self.assertEqual(clean["tg_upscale_face_restore"], "gfpgan_v14")
        self.assertEqual(clean["tg_upscale_during_render"], "defer")

    def test_extract_image_info_photo_and_document(self) -> None:
        photo_msg = {
            "photo": [
                {"file_id": "small", "width": 100, "height": 100, "file_size": 1000},
                {"file_id": "large", "width": 1280, "height": 720, "file_size": 95000},
            ]
        }
        info = TelegramRemoteBot._extract_image_info(photo_msg)
        self.assertIsNotNone(info)
        assert info is not None
        self.assertEqual(info["file_id"], "large")
        self.assertEqual(info["kind"], "photo")

        doc_img = {
            "document": {
                "file_id": "doc_png",
                "file_name": "render_shot.PNG",
                "mime_type": "image/png",
                "file_size": 250000,
            }
        }
        info_doc = TelegramRemoteBot._extract_image_info(doc_img)
        self.assertIsNotNone(info_doc)
        assert info_doc is not None
        self.assertEqual(info_doc["file_id"], "doc_png")
        self.assertEqual(info_doc["ext"], ".png")
        self.assertEqual(info_doc["stem"], "render_shot")

        doc_audio = {
            "document": {
                "file_id": "doc_mp3",
                "file_name": "voice.mp3",
                "mime_type": "audio/mpeg",
            }
        }
        self.assertIsNone(TelegramRemoteBot._extract_image_info(doc_audio))

    def test_process_upscale_job_sends_document_and_cleans_temp(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)

            class _FakeUpscaler:
                def list_installed_upscale_models(self) -> list[dict[str, Any]]:
                    return [{"id": "4x_ultrasharp", "name": "4x-UltraSharp", "engine": "onnx", "scale": 4}]

                def list_installed_face_models(self) -> list[dict[str, Any]]:
                    return [{"id": "codeformer", "name": "CodeFormer"}]

                def resolve_available_upscale_model(self, *_a: Any, **_kw: Any) -> dict[str, Any]:
                    return {"id": "4x_ultrasharp", "name": "4x-UltraSharp", "engine": "onnx", "scale": 4}

                def upscale_external_file(
                    self, src_path: Path, dest_dir: Path, **kwargs: Any
                ) -> dict[str, Any]:
                    out_p = Path(dest_dir) / "shot_4x.png"
                    Image.new("RGB", (64, 64), (80, 120, 200)).save(out_p, format="PNG")
                    return {
                        "ok": True,
                        "output_path": str(out_p),
                        "filename": out_p.name,
                        "model_id": "4x_ultrasharp",
                        "model_name": "4x-UltraSharp",
                        "scale_mode": kwargs.get("scale_mode") or "4x",
                        "provider": "CUDAExecutionProvider",
                        "src_width": 16,
                        "src_height": 16,
                        "width": 64,
                        "height": 64,
                        "size_bytes": out_p.stat().st_size,
                        "size_label": "1 КБ",
                        "format": "PNG",
                        "fallback_note": "",
                        "faces_restored": 0,
                        "elapsed": 0.42,
                    }

            class _FakeAPI:
                _upscaler = _FakeUpscaler()
                shown_called = False

                def get_settings_snapshot(self) -> dict[str, Any]:
                    return {
                        "tg_upscale_enabled": True,
                        "tg_upscale_model": "auto",
                        "tg_upscale_scale": "4x",
                        "tg_upscale_format": "PNG",
                        "tg_upscale_face_restore": "none",
                        "tg_upscale_during_render": "ask",
                    }

                def get_render_status(self) -> dict[str, Any]:
                    return {"running": False}

                def show_main_window(self) -> dict[str, Any]:
                    self.shown_called = True
                    return {"ok": True}

            api = _FakeAPI()
            bot = TelegramRemoteBot(api)
            sent_docs: list[dict[str, Any]] = []
            deleted_msgs: list[int] = []

            def _fake_download(_tok: str, _fp: str, dest: Path, **_kw: Any) -> dict[str, Any]:
                Image.new("RGB", (16, 16), (20, 40, 60)).save(dest, format="PNG")
                return {"ok": True, "path": str(dest), "size_bytes": dest.stat().st_size}

            def _fake_send_doc(_tok: str, _cid: str, path: Path, **kw: Any) -> dict[str, Any]:
                self.assertTrue(Path(path).is_file())
                sent_docs.append({"name": Path(path).name, "caption": kw.get("caption", ""), "kb": kw.get("reply_markup")})
                return {"ok": True, "result": {"message_id": 777}}

            with patch("app.telegram_bot.UPSCALE_PREVIEW_DIR", tmp_dir), patch(
                "app.telegram_bot.get_telegram_file",
                return_value={"ok": True, "file_path": "photos/f.jpg", "file_size": 1024},
            ), patch(
                "app.telegram_bot.download_telegram_file", side_effect=_fake_download
            ), patch(
                "app.telegram_bot.edit_telegram_message", return_value={"ok": True}
            ), patch(
                "app.telegram_bot.send_telegram_document", side_effect=_fake_send_doc
            ), patch(
                "app.telegram_bot.delete_telegram_message",
                side_effect=lambda _t, _c, mid: deleted_msgs.append(mid) or {"ok": True},
            ):
                bot._process_upscale_job(
                    {
                        "token": "tok",
                        "chat_id": "123",
                        "reply_to": 50,
                        "file_id": "file_abc",
                        "ext": ".jpg",
                        "stem": "shot",
                        "model_id": "auto",
                        "scale_mode": "4x",
                        "out_format": "PNG",
                        "face_restore": "none",
                        "seamless": False,
                        "force_device": None,
                        "status_msg_id": 55,
                    }
                )

            self.assertEqual(len(sent_docs), 1)
            self.assertEqual(sent_docs[0]["name"], "shot_4x.png")
            self.assertIn("16x16 -> 64x64", sent_docs[0]["caption"])
            self.assertEqual(deleted_msgs, [55])
            # Temporary job directory must be cleaned up
            self.assertEqual(list(tmp_dir.iterdir()), [])

            # /show command triggers api.show_main_window()
            with patch("app.telegram_bot.send_telegram_message", return_value={"ok": True}):
                bot._handle_text_message("tok", "123", "/show")
            self.assertTrue(api.shown_called)

    def test_autostart_command_distinguishes_visible_vs_minimized(self) -> None:
        cmd_visible = build_autostart_command(minimized=False)
        cmd_min = build_autostart_command(minimized=True)
        self.assertIn("--autostart", cmd_visible)
        self.assertNotIn("--minimized", cmd_visible)
        self.assertIn("--autostart", cmd_min)
        self.assertIn("--minimized", cmd_min)

    def test_upscale_external_file_onnx_and_size_fallback(self) -> None:
        class _FakeHost:
            _viewer = None
            _stats = None

        svc = UpscalerService(_FakeHost())
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            src = tmp_dir / "input.png"
            # Noisy image so PNG is larger than JPEG
            rng = np.random.default_rng(7)
            arr = rng.integers(0, 256, size=(64, 64, 3), dtype=np.uint8)
            Image.fromarray(arr, mode="RGB").save(src, format="PNG")
            out_dir = tmp_dir / "out"

            class _FakeInp:
                name = "input"
                type = "tensor(float)"
                shape = [1, 3, None, None]

            class _FakeOut:
                name = "output"

            class _FakeSess:
                def get_inputs(self) -> list[Any]:
                    return [_FakeInp()]

                def get_outputs(self) -> list[Any]:
                    return [_FakeOut()]

                def run(self, _outs: Any, feed: dict[str, Any]) -> list[np.ndarray]:
                    x = feed["input"]
                    return [np.repeat(np.repeat(x, 4, axis=2), 4, axis=3)]

            fake_meta = {
                "id": "4x_ultrasharp",
                "name": "4x-UltraSharp",
                "engine": "onnx",
                "scale": 4,
                "filename": "4x-UltraSharp-fp32-opset17.onnx",
                "min_bytes": 1,
            }
            with patch.object(svc, "resolve_available_upscale_model", return_value=fake_meta), patch.object(
                svc, "_ensure_session", return_value=(_FakeSess(), "CPUExecutionProvider")
            ):
                # Normal 2x PNG export
                res = svc.upscale_external_file(
                    src,
                    out_dir,
                    output_stem="my_shot",
                    model_id="auto",
                    scale_mode="2x",
                    out_format="PNG",
                )
                self.assertTrue(res["ok"])
                self.assertEqual(res["width"], 128)
                self.assertEqual(res["height"], 128)
                self.assertEqual(res["format"], "PNG")
                self.assertTrue(Path(res["output_path"]).is_file())
                self.assertEqual(Path(res["output_path"]).name, "my_shot_2x.png")

                # Tight max_output_bytes forces fallback from PNG to JPEG/WEBP
                png_bytes = int(res["size_bytes"])
                res_fb = svc.upscale_external_file(
                    src,
                    out_dir / "fb",
                    output_stem="my_shot",
                    model_id="auto",
                    scale_mode="2x",
                    out_format="PNG",
                    max_output_bytes=max(1000, png_bytes - 100),
                )
                self.assertTrue(res_fb["ok"])
                self.assertIn(res_fb["format"], ("JPEG", "WEBP"))
                self.assertTrue(res_fb["fallback_note"])
                self.assertLessEqual(res_fb["size_bytes"], max(1000, png_bytes - 100))

    def test_render_finished_drains_deferred_upscale_jobs(self) -> None:
        class _FakeAPI:
            def get_settings_snapshot(self) -> dict[str, Any]:
                return {}

            def get_render_status(self) -> dict[str, Any]:
                return {"running": False}

        bot = TelegramRemoteBot(_FakeAPI())
        bot._running = True
        bot._upscale_deferred.append(
            {
                "token": "tok",
                "chat_id": "123",
                "reply_to": 1,
                "file_id": "fid",
                "ext": ".png",
                "stem": "a",
                "model_id": "auto",
                "scale_mode": "4x",
                "out_format": "PNG",
                "face_restore": "none",
                "seamless": False,
                "force_device": None,
                "status_msg_id": 10,
            }
        )
        enqueued: list[dict[str, Any]] = []
        with patch.object(bot, "_enqueue_upscale_job", side_effect=lambda j: enqueued.append(j) or True):
            bot.on_render_finished()
        self.assertEqual(len(enqueued), 1)
        self.assertEqual(len(bot._upscale_deferred), 0)


if __name__ == "__main__":
    unittest.main()
