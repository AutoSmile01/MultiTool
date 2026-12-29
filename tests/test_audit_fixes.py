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
from tests.test_motion_tools import _create_test_png, _create_test_video_with_audio


class AuditSecurityAndCriticalTests(unittest.TestCase):
    def test_p0_1_inspect_blend_passes_disable_autoexec_flag(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            fake_blender = d / "blender.exe"
            fake_blend = d / "scene.blend"
            fake_blender.write_bytes(b"exe")
            fake_blend.write_bytes(b"blend")

            captured_cmd: list[str] = []

            def _fake_popen(cmd: list[str], **_kwargs: Any) -> mock.Mock:
                captured_cmd.extend(cmd)
                out_json = Path(cmd[-1])
                out_json.write_text(
                    json.dumps({"ok": True, "scenes": [], "blender_version": "4.3.2", "active_scene": ""}),
                    encoding="utf-8",
                )
                proc = mock.Mock()
                proc.pid = 12345
                proc.returncode = 0
                proc.communicate.return_value = ("", "")
                return proc

            with mock.patch("app.render_engine.subprocess.Popen", side_effect=_fake_popen), mock.patch(
                "app.render_engine.assign_proc_to_job"
            ) as mock_assign:
                res = inspect_blend_file(str(fake_blender), str(fake_blend))
                mock_assign.assert_called_once()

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


class AuditRound2FixesTests(unittest.TestCase):
    """Regression tests for P0/P1/P2 audit fixes (2026-12-28)."""

    def test_p0_1_dispatcher_preserves_terminal_per_file_and_model_events(self) -> None:
        from app.window_utils import WindowEventDispatcher

        disp = WindowEventDispatcher()
        try:
            win = mock.Mock()
            win.native = None
            win.events.closed.is_set.return_value = False
            delivered: list[str] = []
            gate = threading.Event()

            def _slow_eval(js: str) -> None:
                gate.wait(timeout=2.0)
                delivered.append(js)

            win.evaluate_js.side_effect = _slow_eval
            disp.mark_ready(win)

            # Enqueue blocker so subsequent items sit in queue together
            disp.enqueue(win, "ping", {"n": 0})
            time.sleep(0.03)
            # File 0 intermediate ticks coalesce, terminal "done" must survive file 1 "processing"
            disp.enqueue(win, "upscaler_progress", {"file_index": 0, "file_status": "processing", "percent": 10})
            disp.enqueue(win, "upscaler_progress", {"file_index": 0, "file_status": "processing", "percent": 50})
            disp.enqueue(win, "upscaler_progress", {"file_index": 0, "file_status": "done", "output_path": "f0.png"})
            disp.enqueue(win, "upscaler_progress", {"file_index": 1, "file_status": "processing", "percent": 55})
            # Parallel model downloads: model A ready must survive model B downloading tick
            disp.enqueue(win, "upscaler_model_progress", {"model_id": "mA", "status": "downloading", "percent": 40})
            disp.enqueue(win, "upscaler_model_progress", {"model_id": "mA", "status": "ready", "percent": 100})
            disp.enqueue(win, "upscaler_model_progress", {"model_id": "mB", "status": "downloading", "percent": 20})

            gate.set()
            deadline = time.monotonic() + 2.0
            while len(delivered) < 5 and time.monotonic() < deadline:
                time.sleep(0.02)

            joined = "\n".join(delivered)
            self.assertIn('"output_path": "f0.png"', joined)
            self.assertIn('"file_index": 1', joined)
            self.assertIn('"model_id": "mA", "status": "ready"', joined)
            self.assertIn('"model_id": "mB", "status": "downloading"', joined)
            # Intermediate ticks for file 0 (10%, 50%) and model A (40%) must have been evicted
            self.assertNotIn('"percent": 10}', joined)
            self.assertNotIn('"percent": 50}', joined)
            self.assertNotIn('"percent": 40}', joined)
        finally:
            disp.stop()

    def test_p0_3_and_p1_14_and_p1_13_upscaler_fixes(self) -> None:
        import numpy as np
        from app.services.upscaler_service import UpscalerService

        api = mock.Mock()
        api.get_render_status.return_value = {"running": False}
        svc = UpscalerService(api)

        # P1-13: Odd dimensions must be padded to even and cropped back to th*scale x tw*scale
        seen_shapes: list[tuple[int, ...]] = []

        class _FakeMeta:
            def __init__(self, name: str, shape: list[Any], typ: str = "tensor(float)") -> None:
                self.name = name
                self.shape = shape
                self.type = typ

        class _FakeSession:
            def get_inputs(self) -> list[Any]:
                return [_FakeMeta("in", [1, 3, "h", "w"])]

            def get_outputs(self) -> list[Any]:
                return [_FakeMeta("out", [1, 3, "h2", "w2"])]

            def run(self, _outs: Any, feed: dict[str, Any]) -> list[Any]:
                arr = feed["in"]
                seen_shapes.append(tuple(arr.shape))
                self.assert_even(arr.shape[2], arr.shape[3])
                return [np.zeros((1, 3, arr.shape[2] * 2, arr.shape[3] * 2), dtype=np.float32)]

            @staticmethod
            def assert_even(h: int, w: int) -> None:
                if h % 2 != 0 or w % 2 != 0:
                    raise RuntimeError("pixel_unshuffle requires even H and W")

            def get_providers(self) -> list[str]:
                return ["CPUExecutionProvider"]

        runner = svc._make_session_runner(_FakeSession(), model_scale=2)
        out = runner(np.zeros((31, 33, 3), dtype=np.float32))
        self.assertEqual(seen_shapes, [(1, 3, 32, 34)])
        self.assertEqual(out.shape, (62, 66, 3))

        # P1-14: Cache-hit on CPU must return "CPUExecutionProvider", not "cpu"
        fake_sess = _FakeSession()
        svc._session = fake_sess
        svc._session_key = ("4x_ultrasharp", "cpu")
        svc._actual_provider = "CPUExecutionProvider"
        with mock.patch.object(svc, "get_hardware_info", return_value={"gpu_available": False, "gpu_provider": ""}):
            with mock.patch.object(Path, "is_file", return_value=True), mock.patch.object(
                Path, "stat", return_value=mock.Mock(st_size=100_000_000)
            ):
                sess, prov = svc._ensure_session("4x_ultrasharp", "cpu")
        self.assertIs(sess, fake_sess)
        self.assertEqual(prov, "CPUExecutionProvider")

        # P0-3 + P1-18: delete_model rejects active download without deadlock
        svc._downloads["4x_ultrasharp"] = threading.Event()
        res_dl = svc.delete_model("4x_ultrasharp")
        self.assertFalse(res_dl["ok"])
        svc._downloads.clear()

        # P2-21: empty dest path/dir rejected before Path("") == "."
        res_dir = svc.save_all_staged_to_dir(["dummy.png"], "")
        self.assertFalse(res_dir["ok"])

        # P1-20 + P1-17: bad option or empty custom_dir does not stick _batch_running
        with tempfile.TemporaryDirectory() as tmp:
            img_p = Path(tmp) / "a.png"
            _create_test_png(img_p)
            fake_stat = mock.Mock(st_size=100_000_000, st_mode=0o100644)
            with mock.patch.object(UpscalerService, "_model_path", return_value=img_p), mock.patch.object(
                Path, "stat", return_value=fake_stat
            ):
                bad_res = svc.start_batch(
                    [str(img_p)],
                    {"model_id": "realesrgan_x4plus", "exact_side": "not_a_number"},
                )
                self.assertFalse(bad_res["ok"])
                self.assertFalse(svc._batch_running)
                empty_dir_res = svc.start_batch(
                    [str(img_p)],
                    {"model_id": "realesrgan_x4plus", "output_mode": "custom_dir", "output_dir": ""},
                )
                self.assertFalse(empty_dir_res["ok"])
                self.assertFalse(svc._batch_running)

    def test_p1_7_whisper_recovers_cuda_after_cooldown(self) -> None:
        from app.transcriber import WhisperEngine

        eng = WhisperEngine()
        eng._model = object()
        eng._loaded_key = ("large-v3-turbo", "cpu", "int8")
        eng._requested_key = ("large-v3-turbo", "auto", "auto")
        # Cooldown already expired
        eng._cuda_failed = True
        eng._cuda_failed_model = "large-v3-turbo"
        eng._cuda_failed_at = time.monotonic() - 999.0

        fake_cuda_model = object()
        fake_fw = mock.MagicMock()
        fake_fw.WhisperModel.return_value = fake_cuda_model
        with mock.patch.object(
            WhisperEngine,
            "detect_hardware",
            return_value={"cuda_available": True, "cuda_devices": 1, "recommended_device": "cuda"},
        ), mock.patch.dict("sys.modules", {"faster_whisper": fake_fw}):
            model, used_dev, used_compute = eng._ensure_model("large-v3-turbo", "auto", "auto")
        self.assertIs(model, fake_cuda_model)
        self.assertEqual(used_dev, "cuda")
        self.assertEqual(used_compute, "float16")

    def test_p1_8_dictation_hud_hidden_position_persists(self) -> None:
        from app.dictation_hud import DictationHUD

        hud = DictationHUD()
        hud.show_recording(position="hidden")
        self.assertEqual(hud._position, "hidden")
        with mock.patch.object(hud, "_ensure_thread") as mock_ensure:
            hud.show_transcribing("Распознавание...")
            hud.show_status("Готово")
            mock_ensure.assert_not_called()

    def test_p1_12_save_history_mutates_in_place_and_cleans_sidecar(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            hist_file = tmp_dir / "history.json"
            with mock.patch.object(config, "HISTORY_FILE", hist_file), mock.patch.object(
                config, "MAX_HISTORY_ITEMS", 3
            ), mock.patch.object(config, "_SIDECAR_SEGMENTS_THRESHOLD", 2):
                items = [
                    {"id": f"id{i}", "text": f"t{i}", "segments": [{"start": 0, "end": 1, "text": "a"}] * 3}
                    for i in range(5)
                ]
                config.save_history(items)
                # Mutated in-place to MAX_HISTORY_ITEMS
                self.assertEqual(len(items), 3)
                sidecar_dir = config.get_history_items_dir()
                self.assertTrue((sidecar_dir / "id0.json").is_file())
                self.assertFalse((sidecar_dir / "id4.json").exists())

                # Replacing id0 with inline segments removes orphan sidecar
                items[0]["segments_external"] = True
                items[0]["segments"] = [{"start": 0, "end": 1, "text": "short"}]
                config.save_history(items)
                self.assertFalse((sidecar_dir / "id0.json").exists())
                self.assertNotIn("segments_external", items[0])

    def test_p2_28_unc_guard_list_directory(self) -> None:
        from app.system_utils import list_directory_blend_entries

        unc_res = list_directory_blend_entries(r"\\192.0.2.1\share")
        self.assertFalse(unc_res["ok"])
        self.assertIn("UNC", unc_res["error"])

    def test_p2_31_safe_truncate_telegram_html_never_exceeds_limit(self) -> None:
        from app.telegram_notifier import safe_truncate_telegram_text

        payload = "<b>" + ("x" * 100) + "<code>" + ("y" * 20) + "</code></b>"
        for lim in (105, 110, 115, 120, 125):
            out = safe_truncate_telegram_text(payload, lim, parse_mode="HTML")
            self.assertLessEqual(len(out), lim, f"exceeded limit={lim}: len={len(out)} out={out!r}")

    def test_p1_25_and_p1_26_telegram_bot_panel_and_deferred_whisper(self) -> None:
        from app.telegram_bot import TelegramRemoteBot

        api = mock.Mock()
        api.get_render_status.return_value = {"running": False}
        bot = TelegramRemoteBot(api)
        bot._panel_message_id = None

        # P1-25: Clicking tw:txt on a transcript message must NOT hijack _panel_message_id
        with mock.patch("app.telegram_bot.answer_callback_query"), mock.patch.object(
            bot, "_send_whisper_export_doc", return_value={"ok": True}
        ):
            bot._handle_callback(
                "tok",
                "123",
                {"id": "cq1", "data": "tw:txt:abc123", "message": {"message_id": 777}},
            )
        self.assertIsNone(bot._panel_message_id)

        # P1-26: Clicking tw:def when render already finished enqueues immediately instead of hanging
        bot._whisper_pending["w1"] = {
            "token": "tok",
            "chat_id": "123",
            "file_id": "f1",
            "ext": ".ogg",
            "title": "Voice",
        }
        with mock.patch("app.telegram_bot.answer_callback_query"), mock.patch(
            "app.telegram_bot.edit_telegram_message"
        ), mock.patch.object(bot, "_enqueue_whisper_job", return_value=True) as mock_enq:
            bot._handle_callback(
                "tok",
                "123",
                {"id": "cq2", "data": "tw:def:w1", "message": {"message_id": 888}},
            )
            mock_enq.assert_called_once()
        self.assertEqual(len(bot._whisper_deferred), 0)

    def test_p2_14_and_p2_16_converter_defaults_and_empty_custom_dir(self) -> None:
        from app.services.converter_service import ConverterService

        self.assertEqual(
            config.DEFAULT_SETTINGS["converter_favorite_presets"],
            ["webp85", "mp4_h264", "aud_mp3_320"],
        )
        svc = ConverterService(mock.Mock())
        res_img = svc.start_image_batch(["a.png"], {"output_mode": "custom_dir", "output_dir": ""})
        self.assertFalse(res_img["ok"])
        res_aud = svc.start_audio_batch(["a.mp3"], {"output_mode": "custom_dir", "output_dir": ""})
        self.assertFalse(res_aud["ok"])

    def test_clear_recent_projects_and_history_exposed_and_safe(self) -> None:
        from app.api import _JS_EXPOSED_METHODS
        from app.services.render_service import RenderService
        from app.services.transcriber_service import TranscriberService

        self.assertIn("clear_recent_projects", _JS_EXPOSED_METHODS)
        self.assertIn("clear_history", _JS_EXPOSED_METHODS)

        # RenderService.clear_recent_projects keeps active project while rendering, clears all when idle
        rsvc = RenderService.__new__(RenderService)
        rsvc._lock = threading.RLock()
        rsvc._starting_render = False
        rsvc._inspecting = False
        rsvc._projects = [{"path": r"C:\a.blend"}, {"path": r"C:\b.blend"}]
        rsvc._active_project_path = r"C:\a.blend"
        rsvc._runner = mock.Mock()
        rsvc._runner.get_status.return_value = {"running": True}
        with mock.patch("app.services.render_service.save_projects") as mock_save_proj, mock.patch(
            "app.services.render_service.invalidate_preview_cache"
        ):
            res_busy = rsvc.clear_recent_projects()
            self.assertTrue(res_busy["ok"])
            self.assertTrue(res_busy["kept_active"])
            self.assertEqual(res_busy["removed"], 1)
            self.assertEqual(len(res_busy["projects"]), 1)
            self.assertEqual(res_busy["projects"][0]["path"], r"C:\a.blend")

            rsvc._runner.get_status.return_value = {"running": False}
            res_idle = rsvc.clear_recent_projects()
            self.assertTrue(res_idle["ok"])
            self.assertFalse(res_idle["kept_active"])
            self.assertEqual(res_idle["removed"], 1)
            self.assertEqual(res_idle["projects"], [])
            self.assertEqual(rsvc._active_project_path, "")
            self.assertEqual(mock_save_proj.call_count, 2)

        # TranscriberService.clear_history blocks during active recording/transcription and wipes sidecars when idle
        tsvc = TranscriberService.__new__(TranscriberService)
        tsvc._lock = threading.RLock()
        tsvc._transcribing = False
        tsvc._starting_rec = False
        tsvc._stopping_rec = False
        tsvc._dictation_active = False
        tsvc._dictation_transcribing = False
        tsvc._history = [{"id": "h1", "text": "one"}, {"id": "h2", "text": "two"}]
        tsvc._recorder = mock.Mock()
        tsvc._recorder.get_status.return_value = {"recording": True}
        tsvc._emit_stats_updated = mock.Mock()
        res_rec = tsvc.clear_history()
        self.assertFalse(res_rec["ok"])
        self.assertEqual(len(tsvc._history), 2)

        tsvc._recorder.get_status.return_value = {"recording": False}
        with mock.patch("app.services.transcriber_service.delete_history_item_segments") as mock_del_seg, mock.patch(
            "app.services.transcriber_service.save_history"
        ) as mock_save_hist:
            res_ok = tsvc.clear_history()
            self.assertTrue(res_ok["ok"])
            self.assertEqual(res_ok["removed"], 2)
            self.assertEqual(res_ok["history"], [])
            self.assertEqual(mock_del_seg.call_count, 2)
            mock_save_hist.assert_called_once_with([])
            tsvc._emit_stats_updated.assert_called_once()


class AuditRound3AndDnDFixesTests(unittest.TestCase):
    def test_native_webview2_dnd_binding_no_dragover_dom_handler(self) -> None:
        from app.main import _bind_drag_and_drop, _extract_webview2_drop_paths, _unbind_drag_and_drop

        # Fake CoreWebView2File objects including Cyrillic, % sign, and duplicate path
        class _FakeFile:
            def __init__(self, path: str) -> None:
                self.Path = path

        extracted = _extract_webview2_drop_paths(
            [
                _FakeFile(r"C:\Рендеры\кадр_50%.png"),
                _FakeFile(r"C:\Рендеры\кадр_50%.png"),
                _FakeFile(r"D:\Textures\Folder"),
                object(),
            ]
        )
        self.assertEqual(extracted, [r"C:\Рендеры\кадр_50%.png", r"D:\Textures\Folder"])

        # Fake WebView2 control with multicast += / -= event
        class _FakeEvent:
            def __init__(self) -> None:
                self.handlers: list[Any] = []

            def __iadd__(self, fn: Any) -> "_FakeEvent":
                self.handlers.append(fn)
                return self

            def __isub__(self, fn: Any) -> "_FakeEvent":
                if fn in self.handlers:
                    self.handlers.remove(fn)
                return self

        fake_wv = mock.Mock()
        fake_wv.WebMessageReceived = _FakeEvent()
        fake_window = mock.Mock()
        fake_window.native = mock.Mock(webview=fake_wv)
        fake_api = mock.Mock()
        done_ev = threading.Event()
        received: list[list[str]] = []

        def _capture(paths: list[str]) -> dict[str, Any]:
            received.append(paths)
            done_ev.set()
            return {"ok": True}

        fake_api.handle_dropped_paths.side_effect = _capture
        dnd_state: dict[str, object] = {"bound": False, "closed": False}

        _bind_drag_and_drop(fake_window, fake_api, dnd_state)
        self.assertTrue(dnd_state["bound"])
        self.assertEqual(len(fake_wv.WebMessageReceived.handlers), 1)

        # Simulate WebView2 WebMessageReceived for FilesDropped
        args = mock.Mock()
        args.get_WebMessageAsJson.return_value = '"FilesDropped"'
        args.get_AdditionalObjects.return_value = [_FakeFile(r"C:\img\test_100%.png")]
        fake_wv.WebMessageReceived.handlers[0](fake_wv, args)
        self.assertTrue(done_ev.wait(timeout=2.0))
        self.assertEqual(received, [[r"C:\img\test_100%.png"]])

        # Unbind removes handler cleanly
        _unbind_drag_and_drop(dnd_state)
        self.assertEqual(len(fake_wv.WebMessageReceived.handlers), 0)

    def test_handle_dropped_paths_unc_upscaler_download_and_converter_busy(self) -> None:
        from app.api import MultiToolAPI

        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            imgs = []
            for i in range(3):
                p = d / f"img_{i}.png"
                _create_test_png(p)
                imgs.append(str(p))

            api = MultiToolAPI.__new__(MultiToolAPI)
            emitted: list[tuple[str, dict[str, Any]]] = []
            api._emit = lambda name, payload, target="main": emitted.append((name, payload))
            api.get_settings_snapshot = lambda: {"active_tool": "upscaler"}

            # UNC path rejected immediately
            res_unc = api.handle_dropped_paths([r"\\192.0.2.1\share\a.png"])
            self.assertFalse(res_unc["ok"])
            self.assertEqual(emitted[-1][0], "drop_error")

            # Upscaler downloading model (is_busy=True, is_batch_running=False) still accepts dropped images
            api._upscaler = mock.Mock()
            api._upscaler.is_busy.return_value = True
            api._upscaler.is_batch_running.return_value = False
            res_dl = api.handle_dropped_paths([imgs[0]])
            self.assertTrue(res_dl["ok"])
            self.assertEqual(emitted[-1][0], "upscaler_files_dropped")

            # Upscaler actively running batch rejects drop
            api._upscaler.is_batch_running.return_value = True
            res_busy = api.handle_dropped_paths([imgs[0]])
            self.assertFalse(res_busy["ok"])
            self.assertEqual(emitted[-1][0], "drop_error")

            # Cross-tab drop of >2 images while converter is busy does not mutate active converter queue
            api.get_settings_snapshot = lambda: {"active_tool": "render"}
            api._converter = mock.Mock()
            api._converter.is_busy.return_value = True
            res_conv_busy = api.handle_dropped_paths(imgs)
            self.assertFalse(res_conv_busy["ok"])
            self.assertEqual(emitted[-1][0], "drop_error")

    def test_autostart_command_exact_dir_match_no_sibling_prefix(self) -> None:
        from app.system_utils import _autostart_command_matches_base_dir

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dir_a = root / "MultiTool"
            dir_b = root / "MultiTool2"
            dir_a.mkdir()
            dir_b.mkdir()
            self.assertTrue(
                _autostart_command_matches_base_dir(f'"{dir_a / "MultiTool.exe"}" --minimized', base_dir=dir_a)
            )
            self.assertFalse(
                _autostart_command_matches_base_dir(f'"{dir_b / "MultiTool.exe"}" --minimized', base_dir=dir_a)
            )
            self.assertTrue(
                _autostart_command_matches_base_dir(
                    f'cmd.exe /c cd /d "{dir_a}" && start "" "{dir_a / ".venv" / "Scripts" / "pythonw.exe"}" -m app.main',
                    base_dir=dir_a,
                )
            )

    def test_stats_non_finite_float_does_not_wipe_stats(self) -> None:
        from app.services.stats_service import StatsService

        with tempfile.TemporaryDirectory() as tmp:
            sf = Path(tmp) / "stats.json"
            sf.write_text(
                '{"render": {"frames_rendered": 42, "render_time_sec": Infinity}, "upscaler": {"images_upscaled": 7}}',
                encoding="utf-8",
            )
            svc = StatsService(stats_file=sf)
            snap = svc.get_snapshot()
            self.assertEqual(snap["tools"]["render"]["frames_rendered"], 42)
            self.assertEqual(snap["tools"]["render"]["render_time_sec"], 0.0)
            self.assertEqual(snap["tools"]["upscaler"]["images_upscaled"], 7)

    def test_history_sidecar_preserved_on_read_error_and_null_timestamps_export(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            hist_file = tmp_dir / "history.json"
            with mock.patch.object(config, "HISTORY_FILE", hist_file), mock.patch.object(
                config, "_SIDECAR_SEGMENTS_THRESHOLD", 2
            ):
                items = [
                    {"id": "keep1", "text": "hello", "segments": [{"start": 0, "end": 1, "text": "a"}] * 3}
                ]
                config.save_history(items)
                sidecar = config.get_history_items_dir() / "keep1.json"
                self.assertTrue(sidecar.is_file())

                # Simulate transient read failure during load_history
                with mock.patch.object(config, "load_history_item_segments", return_value=None):
                    loaded = config.load_history()
                self.assertNotIn("segments", loaded[0])
                self.assertTrue(loaded[0].get("segments_external"))

                # Saving unrelated edits must NOT delete the sidecar file
                config.save_history(loaded)
                self.assertTrue(sidecar.is_file())

        # build_export_content handles None / malformed timestamps in md and timestamped txt
        item = {
            "title": "Test",
            "text": "Hi",
            "segments": [
                {"start": None, "end": None, "text": "First"},
                {"start": "bad", "end": "bad", "text": "Second"},
                "not_a_dict",
            ],
        }
        md_out = config.build_export_content(item, "md")
        txt_out = config.build_export_content(item, "txt", include_timestamps=True)
        self.assertIn("First", md_out)
        self.assertIn("Second", txt_out)

    def test_viewer_sequence_unc_guard_and_no_allowlist_eviction(self) -> None:
        from app.services.viewer_service import ViewerService

        vs = ViewerService(mock.Mock())
        try:
            unc_res = vs.load_sequence(r"\\192.0.2.1\share\seq")
            self.assertFalse(unc_res["ok"])

            with tempfile.TemporaryDirectory() as tmp:
                d = Path(tmp)
                for i in range(1, 5):
                    _create_test_png(d / f"frame_{i:04d}.png")
                before_files = len(vs._allowed_files)
                seq_res = vs.load_sequence(str(d))
                self.assertTrue(seq_res["ok"])
                # Folder is allowlisted in _allowed_dirs without flooding _allowed_files
                self.assertEqual(len(vs._allowed_files), before_files)
                self.assertGreaterEqual(len(vs._allowed_dirs), 1)
        finally:
            vs.shutdown()

    def test_converter_empty_and_unc_inspect_guards_and_anim_cap(self) -> None:
        from app.services.converter_service import ConverterService

        svc = ConverterService(mock.Mock())
        res_empty_vid = svc.inspect_video_source("")
        self.assertFalse(res_empty_vid["ok"])
        res_unc_vid = svc.inspect_video_source(r"\\192.0.2.1\share\v.mp4")
        self.assertFalse(res_unc_vid["ok"])

        res_img = svc.inspect_images(["", r"\\192.0.2.1\share\a.png"])
        self.assertEqual(res_img["items"], [])
        self.assertEqual(len(res_img["skipped"]), 2)

        res_aud = svc.inspect_audio_files(["", r"\\192.0.2.1\share\a.mp3"])
        self.assertEqual(res_aud["items"], [])
        self.assertEqual(len(res_aud["skipped"]), 2)

    def test_render_specific_frames_invalid_input_and_rename_speaker_no_space(self) -> None:
        from app.services.render_service import RenderService
        from app.services.transcriber_service import TranscriberService

        rsvc = RenderService.__new__(RenderService)
        bad_res = rsvc.render_specific_frames("a.blend", {"name": "Scene"}, ["not_an_int"])  # type: ignore[list-item]
        self.assertFalse(bad_res["ok"])

        tsvc = TranscriberService.__new__(TranscriberService)
        tsvc._lock = threading.RLock()
        tsvc._history = [
            {
                "id": "i1",
                "text": "Человек 1:Привет без пробела\nЧеловек 1: С пробелом",
                "speakers": {"speaker_1": "Человек 1", "speaker_2": "Человек 2"},
                "segments": [],
            }
        ]
        tsvc._sync_saved_file = mock.Mock()
        tsvc._emit_stats_updated = mock.Mock()
        with mock.patch("app.services.transcriber_service.save_history"):
            res = tsvc.rename_speaker("i1", "speaker_1", "Алексей")
        self.assertTrue(res["ok"])
        self.assertIn("Алексей:Привет без пробела", res["item"]["text"])
        self.assertIn("Алексей: С пробелом", res["item"]["text"])

    def test_diarizer_phantom_cluster_merges_non_minimal_candidate(self) -> None:
        import numpy as np
        from app.diarizer import _agglomerative_cosine_cluster

        # Cluster 0: 2 short segments (0.4s total, NOT single-segment -> cannot be phantom-merged)
        # Cluster 1: 1 short blip (0.8s, similar to cluster 2 -> SHOULD be phantom-merged!)
        # Cluster 2: main speaker (10.0s)
        emb = np.array(
            [
                [1.0, 0.0, 0.0],
                [1.0, 0.0, 0.0],
                [0.0, 0.85, 0.52678],
                [0.0, 1.0, 0.0],
            ],
            dtype=np.float32,
        )
        # Normalize rows
        emb = emb / np.linalg.norm(emb, axis=1, keepdims=True)
        weights = np.array([0.2, 0.2, 0.8, 10.0], dtype=np.float32)
        labels = _agglomerative_cosine_cluster(
            emb,
            weights,
            num_speakers=0,
            sim_threshold=0.92,
            centroid_merge_threshold=0.92,
            phantom_merge_sim=0.70,
        )
        # Segment 2 (blip) should merge with segment 3 (main speaker)
        self.assertEqual(labels[2], labels[3])
        self.assertEqual(len(set(labels)), 2)

    def test_frontend_dnd_no_pywebview_dragover_freeze(self) -> None:
        root = Path(__file__).resolve().parent.parent
        main_src = (root / "app" / "main.py").read_text(encoding="utf-8")
        app_js = (root / "app" / "web" / "app.js").read_text(encoding="utf-8")
        styles_css = (root / "app" / "web" / "styles.css").read_text(encoding="utf-8")

        self.assertNotIn("events.dragover +=", main_src)
        self.assertIn("WebMessageReceived", main_src)
        self.assertIn('postMessageWithAdditionalObjects("FilesDropped"', app_js)
        self.assertIn("-webkit-user-drag: none", styles_css)
        self.assertIn("pointer-events: none", styles_css)


if __name__ == "__main__":
    unittest.main(verbosity=2)
