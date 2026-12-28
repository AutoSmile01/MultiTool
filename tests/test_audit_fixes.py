from __future__ import annotations

import hashlib
import hmac
import json
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any
from unittest import mock

import av

from app import config
from app.media_utils import MAX_SEQUENCE_SLOTS, detect_sequence_in_folder
from app.render_domain import sanitize_remote_scenes, scan_scene_frames
from app.render_engine import inspect_blend_file
from app.services.converter_service import ConverterService
from app.services.render_service import RenderService
from app.services.transcriber_service import TranscriberService
from app.system_utils import is_path_within_root, list_directory_blend_entries
from app.transcriber import WhisperEngine
from app.webapp_server import MiniAppServer, validate_telegram_init_data
from tests.test_motion_tools import _create_test_png, _create_test_video_with_audio


def _build_signed_init_data(bot_token: str, user_id: str, auth_date: int | None = None) -> str:
    params = {
        "auth_date": str(int(auth_date if auth_date is not None else time.time())),
        "user": json.dumps({"id": int(user_id), "first_name": "Max"}, separators=(",", ":")),
    }
    data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(params.items()))
    secret_key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    sig = hmac.new(secret_key, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()
    params["hash"] = sig
    return urllib.parse.urlencode(params)


class AuditSecurityAndCriticalTests(unittest.TestCase):
    def test_p0_1_inspect_blend_passes_disable_autoexec_flag(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            fake_blender = d / "blender.exe"
            fake_blend = d / "scene.blend"
            fake_blender.write_bytes(b"exe")
            fake_blend.write_bytes(b"blend")

            captured_cmd: list[str] = []

            def _fake_run(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
                captured_cmd.extend(cmd)
                out_json = Path(cmd[-1])
                out_json.write_text(
                    json.dumps({"ok": True, "scenes": [], "blender_version": "4.3.2", "active_scene": ""}),
                    encoding="utf-8",
                )
                return subprocess.CompletedProcess(cmd, 0, "", "")

            with mock.patch("app.render_engine.subprocess.run", side_effect=_fake_run):
                res = inspect_blend_file(str(fake_blender), str(fake_blend))

            self.assertTrue(res["ok"])
            self.assertIn("-Y", captured_cmd)
            self.assertNotIn("-y", captured_cmd)

    def test_p0_3_is_path_within_root_and_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            allowed = base / "allowed"
            outside = base / "outside"
            allowed.mkdir()
            outside.mkdir()
            in_file = allowed / "ok.blend"
            out_file = outside / "secret.blend"
            in_file.write_bytes(b"1")
            out_file.write_bytes(b"2")

            self.assertTrue(is_path_within_root(in_file, allowed))
            self.assertFalse(is_path_within_root(out_file, allowed))
            self.assertTrue(is_path_within_root(out_file, ""))
            # Missing configured allowed_root must fail closed
            self.assertFalse(is_path_within_root(in_file, base / "nonexistent_dir"))

            denied = list_directory_blend_entries(str(outside), allowed_root=str(allowed))
            self.assertFalse(denied["ok"])

    def test_p0_3_miniapp_hmac_and_project_load_root_guard(self) -> None:
        bot_token = "123456:TEST_TOKEN_SECRET"
        chat_id = "987654321"
        init_data = _build_signed_init_data(bot_token, chat_id)

        ok, err = validate_telegram_init_data(init_data, bot_token, chat_id)
        self.assertTrue(ok, err)
        ok_bad, _ = validate_telegram_init_data(init_data, "wrong:token", chat_id)
        self.assertFalse(ok_bad)
        ok_uid, _ = validate_telegram_init_data(init_data, bot_token, "111111")
        self.assertFalse(ok_uid)
        ok_old, _ = validate_telegram_init_data(
            _build_signed_init_data(bot_token, chat_id, auth_date=int(time.time()) - 90000),
            bot_token,
            chat_id,
        )
        self.assertFalse(ok_old)

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            allowed = base / "projects"
            outside = base / "other"
            allowed.mkdir()
            outside.mkdir()
            allowed_blend = allowed / "good.blend"
            outside_blend = outside / "bad.blend"
            allowed_blend.write_bytes(b"a")
            outside_blend.write_bytes(b"b")

            loaded: list[str] = []

            class _FakeAPI:
                def get_settings_snapshot(self) -> dict[str, Any]:
                    return {
                        "telegram_bot_token": bot_token,
                        "telegram_chat_id": chat_id,
                        "telegram_projects_dir": str(allowed),
                    }

                def get_render_status(self) -> dict[str, Any]:
                    return {"running": False}

                def load_blend_project(self, path: str) -> dict[str, Any]:
                    loaded.append(path)
                    return {"ok": True, "loading": True}

            srv = MiniAppServer(_FakeAPI())
            port = srv.start()
            try:
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

                # Attempt to load .blend outside allowed root -> 403
                req_bad = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/project/load",
                    data=json.dumps({"path": str(outside_blend)}).encode("utf-8"),
                    headers={
                        "Content-Type": "application/json",
                        "X-Telegram-Init-Data": init_data,
                    },
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    opener.open(req_bad, timeout=5)
                self.assertEqual(ctx.exception.code, 403)
                self.assertEqual(loaded, [])

                # Attempt to load .blend inside allowed root -> 200
                req_ok = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/project/load",
                    data=json.dumps({"path": str(allowed_blend)}).encode("utf-8"),
                    headers={
                        "Content-Type": "application/json",
                        "X-Telegram-Init-Data": init_data,
                    },
                    method="POST",
                )
                with opener.open(req_ok, timeout=5) as resp:
                    self.assertEqual(resp.status, 200)
                self.assertEqual(loaded, [str(allowed_blend)])
            finally:
                srv.stop()

    def test_sanitize_remote_scenes_blocks_output_dir_override(self) -> None:
        existing = [
            {
                "name": "SceneA",
                "enabled": True,
                "frame_start": 1,
                "frame_end": 100,
                "frame_step": 1,
                "output_dir": r"F:\renders\SceneA",
            }
        ]
        incoming = [
            {
                "name": "SceneA",
                "enabled": False,
                "frame_start": 10,
                "frame_end": 50,
                "frame_step": 2,
                "output_dir": r"C:\Windows\System32",
            }
        ]
        cleaned = sanitize_remote_scenes(existing, incoming)
        self.assertIsNotNone(cleaned)
        assert cleaned is not None
        self.assertEqual(cleaned[0]["output_dir"], r"F:\renders\SceneA")
        self.assertFalse(cleaned[0]["enabled"])
        self.assertEqual(cleaned[0]["frame_start"], 10)
        self.assertEqual(cleaned[0]["frame_end"], 50)
        self.assertEqual(cleaned[0]["frame_step"], 2)


class AuditFunctionalFixTests(unittest.TestCase):
    def test_p1_3_apply_replacements_persists_segments_and_saved_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            hist_file = d / "history.json"
            saved_txt = d / "note.txt"
            saved_txt.write_text("old", encoding="utf-8")
            initial_item = {
                "id": "item-1",
                "title": "Test",
                "text": "Привет блендер мир",
                "segments": [
                    {"start": 0.0, "end": 2.0, "text": "Привет блендер"},
                    {"start": 2.0, "end": 4.0, "text": "блендер мир"},
                ],
                "speakers": {},
                "duration": 4.0,
                "language": "ru",
                "source_type": "mic",
                "saved_path": str(saved_txt),
                "saved_include_timestamps": True,
            }
            hist_file.write_text(json.dumps([initial_item], ensure_ascii=False), encoding="utf-8")

            events: list[tuple[str, dict[str, Any], str]] = []

            class _FakeHost:
                def get_settings_snapshot(self) -> dict[str, Any]:
                    return {
                        "word_replacements": [{"find": "блендер", "replace": "Blender"}],
                        "replacements_enabled": True,
                    }

                def _emit(self, name: str, payload: dict[str, Any], target: str = "main") -> None:
                    events.append((name, payload, target))

            with mock.patch("app.config.HISTORY_FILE", hist_file):
                svc = TranscriberService(_FakeHost())
                res = svc.apply_replacements_to_item("item-1", text_override="Привет блендер мир!")
                self.assertTrue(res["ok"])
                self.assertEqual(res["item"]["text"], "Привет Blender мир!")
                self.assertEqual(res["item"]["segments"][0]["text"], "Привет Blender")
                self.assertEqual(res["item"]["segments"][1]["text"], "Blender мир")

                reloaded = json.loads(hist_file.read_text(encoding="utf-8"))
                self.assertEqual(reloaded[0]["segments"][0]["text"], "Привет Blender")
                self.assertIn("Привет Blender", saved_txt.read_text(encoding="utf-8"))

    def test_p1_4_sequence_gap_limit_prevents_oom(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            _create_test_png(d / "img_0001.png")
            _create_test_png(d / f"img_{MAX_SEQUENCE_SLOTS + 500}.png")

            seq_res = detect_sequence_in_folder(d)
            self.assertFalse(seq_res["ok"])
            self.assertIn("Слишком большой разрыв", seq_res["error"])

            scan_res = scan_scene_frames(str(d), 1, MAX_SEQUENCE_SLOTS + 500, frame_step=1)
            self.assertFalse(scan_res["ok"])
            self.assertIn("Слишком большой диапазон", scan_res["error"])

    def test_p1_5_video_faststart_interleaved_audio_and_cancel_closes_handles(self) -> None:
        events: list[tuple[str, dict[str, Any]]] = []
        done = threading.Event()

        class _FakeHost:
            def _emit(self, name: str, payload: dict[str, Any], target: str = "main") -> None:
                events.append((name, payload))
                if name == "converter_video_done":
                    done.set()

        conv = ConverterService(_FakeHost())
        try:
            with tempfile.TemporaryDirectory() as tmp:
                d = Path(tmp)
                src_vid = d / "input_av.mp4"
                _create_test_video_with_audio(src_vid, frames=16)

                # Transcode video with audio -> MP4 H.264 (+faststart & interleaved audio)
                out_dir = d / "out"
                res = conv.start_video_job(
                    {
                        "source_path": str(src_vid),
                        "preset": "mp4_h264",
                        "fps": 24,
                        "crf": 22,
                        "output_dir": str(out_dir),
                        "output_name": "interleaved",
                    }
                )
                self.assertTrue(res["ok"])
                self.assertTrue(done.wait(timeout=20))
                payload = next(p for name, p in events if name == "converter_video_done")
                self.assertTrue(payload["ok"], payload)
                out_mp4 = Path(payload["output_path"])
                self.assertTrue(out_mp4.is_file())

                # Verify faststart: moov atom appears before mdat atom
                raw = out_mp4.read_bytes()
                self.assertGreater(raw.find(b"moov"), 0)
                self.assertGreater(raw.find(b"mdat"), 0)
                self.assertLess(raw.find(b"moov"), raw.find(b"mdat"))

                # Verify both video and audio streams are present
                with av.open(str(out_mp4)) as container:
                    types = {s.type for s in container.streams}
                    self.assertIn("video", types)
                    self.assertIn("audio", types)

                # Cancel immediately during GIF/video encode and verify source file can be deleted cleanly (no handle leak)
                cancel_ev = threading.Event()
                cancel_ev.set()
                gif_res = conv._encode_gif(
                    source_path=src_vid,
                    source_type="video",
                    out_path=d / "cancelled.gif",
                    seq_fps=24,
                    gif_fps=12,
                    gif_width=64,
                    tone_map="reinhard",
                    cancel_ev=cancel_ev,
                    t0=time.monotonic(),
                )
                self.assertTrue(gif_res.get("cancelled"))
                src_vid.unlink()  # Must not raise PermissionError on Windows
                self.assertFalse(src_vid.exists())
        finally:
            conv.shutdown()

    def test_p1_7_whisper_sets_cuda_failed_on_transcribe_error(self) -> None:
        engine = WhisperEngine()

        class _BrokenCudaModel:
            def transcribe(self, *_args: Any, **_kwargs: Any) -> Any:
                raise RuntimeError("CUDA out of memory")

        class _CpuModel:
            def transcribe(self, *_args: Any, **_kwargs: Any) -> Any:
                seg = mock.Mock(start=0.0, end=1.0, text="тест", words=None)
                info = mock.Mock(language="ru", language_probability=0.99, duration=1.0)
                return [seg], info

        def _fake_ensure(_model: str, device: str, _compute: str, on_status: Any = None) -> tuple[Any, str, str]:
            if device == "cpu":
                return _CpuModel(), "cpu", "int8"
            return _BrokenCudaModel(), "cuda", "float16"

        import numpy as np

        with (
            mock.patch.object(engine, "_ensure_model", side_effect=_fake_ensure),
            mock.patch("app.transcriber.decode_audio_16k", return_value=np.zeros(16000, dtype=np.float32)),
        ):
            res = engine.transcribe("dummy.wav", device="auto", diarization_enabled=False)

        self.assertEqual(res["device"], "cpu")
        self.assertEqual(res["text"], "тест")
        self.assertTrue(engine._cuda_failed)

    def test_p1_8_render_specific_frames_wires_callbacks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            fake_blender = d / "blender.exe"
            fake_blend = d / "test.blend"
            fake_blender.write_bytes(b"exe")
            fake_blend.write_bytes(b"blend")

            class _FakeHost:
                def get_settings_snapshot(self) -> dict[str, Any]:
                    return {"blender_path": str(fake_blender), "after_finish": "none"}

                def _emit(self, *_args: Any, **_kwargs: Any) -> None:
                    pass

            with mock.patch("app.services.render_service.load_projects", return_value=[]):
                svc = RenderService(_FakeHost())
            captured: dict[str, Any] = {}

            def _fake_start(**kwargs: Any) -> dict[str, Any]:
                captured.update(kwargs)
                return {"ok": True}

            with mock.patch.object(svc._runner, "start", side_effect=_fake_start):
                res = svc.render_specific_frames(
                    str(fake_blend),
                    {"name": "Scene", "output_dir": str(d / "out")},
                    [12, 10, 12],
                )

            self.assertTrue(res["ok"])
            self.assertIsNotNone(captured.get("on_scene_done"))
            self.assertIsNotNone(captured.get("on_queue_done"))
            self.assertEqual(captured["scenes"][0]["frames_list"], [10, 12])

    def test_p2_2_probe_blender_version_uses_cache(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "blender.exe"
            exe.write_bytes(b"fake-blender")
            cache: dict[str, dict[str, Any]] = {}
            dirty = [False]

            fake_proc = subprocess.CompletedProcess([], 0, "Blender 4.3.2\n", "")
            with mock.patch("app.config.subprocess.run", return_value=fake_proc) as mocked_run:
                v1 = config._probe_blender_version(exe, cache=cache, dirty_flag=dirty)
                v2 = config._probe_blender_version(exe, cache=cache, dirty_flag=dirty)

            self.assertEqual(v1, "4.3.2")
            self.assertEqual(v2, "4.3.2")
            self.assertTrue(dirty[0])
            self.assertEqual(mocked_run.call_count, 1)

    def test_p0_4_blender_installs_event_uses_unified_key(self) -> None:
        from app.api import MultiToolAPI

        emitted: list[tuple[str, dict[str, Any], str]] = []

        class _DummyAPI:
            refresh_blender_installations = MultiToolAPI.refresh_blender_installations

            def __init__(self) -> None:
                self._render = mock.Mock()
                self._render.get_blender_installs.return_value = [
                    {"path": r"C:\Blender\blender.exe", "label": "Blender 4.3.2", "version": "4.3.2"}
                ]

            def _emit(self, name: str, payload: dict[str, Any], target: str = "main") -> None:
                emitted.append((name, payload, target))

        dummy = _DummyAPI()
        res = dummy.refresh_blender_installations()
        self.assertEqual(len(res), 1)
        self.assertEqual(len(emitted), 1)
        ev_name, ev_payload, ev_target = emitted[0]
        self.assertEqual(ev_name, "blender_installs_updated")
        self.assertEqual(ev_target, "all")
        self.assertIn("blender_installations", ev_payload)
        self.assertEqual(ev_payload["blender_installations"], res)

    def test_js_bridge_facade_whitelists_methods(self) -> None:
        from app.api import JSBridgeFacade

        class _StubAPI:
            def get_initial_state(self) -> dict[str, Any]:
                return {}

            def converter_start_audio_batch(self, *_a: Any) -> dict[str, Any]:
                return {"ok": True}

            def viewer_pick_image(self, *_a: Any) -> dict[str, Any]:
                return {"ok": True}

            def shutdown(self) -> None:
                pass

            def bind_window(self, *_a: Any) -> None:
                pass

            def _emit(self, *_a: Any) -> None:
                pass

        facade = JSBridgeFacade(_StubAPI())  # type: ignore[arg-type]
        self.assertTrue(callable(getattr(facade, "get_initial_state", None)))
        self.assertTrue(callable(getattr(facade, "converter_start_audio_batch", None)))
        self.assertTrue(callable(getattr(facade, "viewer_pick_image", None)))
        self.assertFalse(hasattr(facade, "shutdown"))
        self.assertFalse(hasattr(facade, "bind_window"))
        self.assertFalse(hasattr(facade, "_emit"))

    def test_window_event_dispatcher_mark_closed_drops_events(self) -> None:
        from app.window_utils import WindowEventDispatcher

        disp = WindowEventDispatcher()
        try:
            win = mock.Mock()
            win.native = None
            disp.mark_ready(win)
            disp.mark_closed(win)
            disp.enqueue(win, "render_log", {"line": "should be dropped"})
            time.sleep(0.08)
            win.evaluate_js.assert_not_called()
        finally:
            disp.stop()

    def test_sanitize_filename_strips_trailing_dots_and_spaces(self) -> None:
        self.assertEqual(config.sanitize_filename("scene... "), "scene")
        self.assertEqual(config.sanitize_filename("   ...  "), "item")

    def test_scan_scene_frames_prefers_matching_scene_prefix(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            for f in range(1, 5):
                _create_test_png(d / f"SceneA_{f:04d}.png")
            for f in (1, 2, 4):
                _create_test_png(d / f"SceneB_{f:04d}.png")
            res = scan_scene_frames(str(d), 1, 4, frame_step=1, scene_name="SceneB")
            self.assertTrue(res["ok"])
            self.assertEqual(res["missing_frames"], [3])

    def test_srt_export_skips_empty_and_normalizes_timestamps(self) -> None:
        item = {
            "text": "fallback",
            "segments": [
                {"start": None, "end": None, "text": "   "},
                {"start": 1.0, "end": 0.5, "text": "Привет"},
                {"start": None, "end": 3.0, "text": "Мир"},
            ],
        }
        srt = config.build_export_content(item, "srt")
        self.assertIn("1\n00:00:01,000 --> 00:00:01,100\nПривет", srt)
        self.assertIn("2\n00:00:00,000 --> 00:00:03,000\nМир", srt)

    def test_preprocess_audio_for_asr_no_boundary_spike(self) -> None:
        import numpy as np
        from app.transcriber import preprocess_audio_for_asr

        # 5 seconds of clean 440 Hz sine (> 65536 samples triggers overlap-add path)
        t = np.arange(80000, dtype=np.float32) / 16000.0
        sig = 0.25 * np.sin(2.0 * np.pi * 440.0 * t).astype(np.float32)
        out = preprocess_audio_for_asr(sig, sample_rate=16000)
        self.assertEqual(out.size, sig.size)
        self.assertLessEqual(float(np.max(np.abs(out[:256]))), 0.35)
        self.assertLessEqual(float(np.max(np.abs(out[-256:]))), 0.35)

    def test_validate_telegram_init_data_non_ascii_hash_no_crash(self) -> None:
        from app.webapp_server import validate_telegram_init_data

        ok, err = validate_telegram_init_data(
            "auth_date=1700000000&user=%7B%22id%22%3A123%7D&hash=%D0%BF%D1%80%D0%B8%D0%B2%D0%B5%D1%82",
            "123456:ABC-DEF",
            "123",
        )
        self.assertFalse(ok)
        self.assertTrue(bool(err))


if __name__ == "__main__":
    unittest.main(verbosity=2)
