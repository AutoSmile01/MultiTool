"""Tests for global PC power timer, user-customizable tab order, and multi-tool statistics."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app import api as api_mod
from app import config
from app.render_domain import AFTER_FINISH_LABELS, sanitize_settings_patch
from app.services.render_service import RenderService
from app.services.stats_service import StatsService


class _StubHostAPI:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict, str]] = []
        self._stats = None

    def _emit(self, event_name: str, payload: dict, target: str = "main") -> None:
        self.events.append((event_name, dict(payload), target))

    def emit_stats_updated(self) -> None:
        self.events.append(("stats_updated", {}, "settings"))

    def get_settings_snapshot(self) -> dict:
        return dict(config.DEFAULT_SETTINGS)


class TestTabOrderSettings(unittest.TestCase):
    def test_default_tab_order_present(self) -> None:
        self.assertIn("tab_order", config.DEFAULT_SETTINGS)
        self.assertEqual(
            config.DEFAULT_SETTINGS["tab_order"],
            ["render", "transcriber", "viewer", "converter", "upscaler"],
        )

    def test_sanitize_tab_order_deduplicates_and_allows_future_tools(self) -> None:
        patch = sanitize_settings_patch(
            {
                "tab_order": [
                    "upscaler",
                    "render",
                    "upscaler",
                    "future_tool_2",
                    "bad tool!",
                    "",
                    "viewer",
                ]
            }
        )
        self.assertEqual(
            patch["tab_order"],
            ["upscaler", "render", "future_tool_2", "viewer"],
        )

    def test_after_finish_accepts_restart(self) -> None:
        self.assertIn("restart", AFTER_FINISH_LABELS)
        patch = sanitize_settings_patch({"after_finish": "restart"})
        self.assertEqual(patch.get("after_finish"), "restart")


class TestPowerTimerService(unittest.TestCase):
    def test_js_whitelist_exposes_power_and_stats_methods(self) -> None:
        for name in ("schedule_pc_power", "get_power_state", "get_all_stats", "reset_stats"):
            self.assertIn(name, api_mod._JS_EXPOSED_METHODS)

    def test_schedule_shutdown_restart_sleep_and_cancel(self) -> None:
        host = _StubHostAPI()
        with mock.patch("app.services.render_service.load_projects", return_value=[]):
            svc = RenderService(host)

        try:
            with mock.patch(
                "app.services.render_service.schedule_pc_shutdown",
                return_value={"ok": True, "delay_sec": 900},
            ) as mock_shut, mock.patch(
                "app.services.render_service.schedule_pc_restart",
                return_value={"ok": True, "delay_sec": 300},
            ) as mock_rst, mock.patch(
                "app.services.render_service.cancel_pc_shutdown",
                return_value={"ok": True},
            ) as mock_cancel:
                res1 = svc.schedule_pc_power_action("shutdown", 900)
                self.assertTrue(res1["ok"])
                mock_shut.assert_called_once_with(900)
                st1 = svc.get_power_state()
                self.assertTrue(st1["scheduled"])
                self.assertEqual(st1["kind"], "shutdown")
                self.assertGreater(st1["remaining_sec"], 0)

                # Rescheduling to restart must cancel prior Windows shutdown first
                res2 = svc.schedule_pc_power_action("restart", 300)
                self.assertTrue(res2["ok"])
                self.assertEqual(mock_cancel.call_count, 1)
                mock_rst.assert_called_once_with(300)
                st2 = svc.get_power_state()
                self.assertTrue(st2["scheduled"])
                self.assertEqual(st2["kind"], "restart")

                # Scheduling sleep cancels previous Windows restart and sets timer
                res3 = svc.schedule_pc_power_action("sleep", 600)
                self.assertTrue(res3["ok"])
                self.assertEqual(mock_cancel.call_count, 2)
                st3 = svc.get_power_state()
                self.assertTrue(st3["scheduled"])
                self.assertEqual(st3["kind"], "sleep")

                # Cancel clears everything
                res_c = svc.cancel_pc_shutdown_action()
                self.assertTrue(res_c["ok"])
                st_c = svc.get_power_state()
                self.assertFalse(st_c["scheduled"])
                self.assertEqual(st_c["kind"], "")

                # Invalid action rejected
                res_bad = svc.schedule_pc_power_action("hibernate", 60)
                self.assertFalse(res_bad["ok"])
        finally:
            svc.shutdown()


class TestMultiToolStatsService(unittest.TestCase):
    def test_record_persist_snapshot_and_reset(self) -> None:
        host = _StubHostAPI()
        with tempfile.TemporaryDirectory() as tmp:
            stats_path = Path(tmp) / "stats.json"
            svc = StatsService(host, stats_file=stats_path)

            svc.record_render_project()
            svc.record_render_project(2)
            svc.record_render_scene(frames=24, elapsed_sec=120.5, partial=False)
            svc.record_render_scene(frames=3, elapsed_sec=15.0, partial=True)
            svc.record_render_partial_progress(frames=5, elapsed_sec=20.0)
            svc.record_render_job(completed_scenes=1)
            svc.record_transcription(source_type="mic", words=300, duration_sec=180.0, language="ru")
            svc.record_transcription(source_type="file", words=210, duration_sec=120.0, language="ru")
            svc.record_transcription(source_type="mic", words=50, duration_sec=30.0, language="en", count=0)
            svc.record_dictation(words=42, duration_sec=18.2, language="ru")
            svc.record_transcription(source_type="telegram", words=90, duration_sec=45.0, language="en")
            svc.record_viewer_image(count=2, is_hdr=True, is_ab_pair=True)
            svc.record_viewer_sequence(frame_count=120)
            svc.record_converter_images(count=5, bg_removed=2, output_bytes=2_500_000)
            svc.record_converter_video(output_bytes=12_000_000, elapsed_sec=32.0, is_audio=False)
            svc.record_converter_audio(count=3, output_bytes=4_000_000)
            svc.record_converter_palette()
            svc.record_upscaler_batch(count=4, megapixels=32.4, faces_restored=2, elapsed_sec=44.1)

            # Reload from disk to verify persistence even when live history/projects are empty
            reloaded = StatsService(stats_file=stats_path)
            snap = reloaded.get_snapshot(
                transcriber_history_stats={
                    "total_count": 0,
                    "mic_count": 0,
                    "file_count": 0,
                    "total_words": 0,
                    "total_sec": 0.0,
                    "top_lang": "-",
                },
                projects_count=0,
            )

            # Backward-compatible flat keys must reflect persistent stats, not cleared history
            self.assertEqual(snap["total_count"], 3)
            self.assertEqual(snap["mic_count"], 1)
            self.assertEqual(snap["file_count"], 1)
            self.assertEqual(snap["total_words"], 650)
            self.assertAlmostEqual(snap["total_sec"], 375.0, places=1)
            self.assertEqual(snap["top_lang"], "RU")

            tools = snap["tools"]
            self.assertEqual(tools["render"]["frames_rendered"], 32)
            self.assertAlmostEqual(tools["render"]["render_time_sec"], 155.5, places=1)
            self.assertEqual(tools["render"]["scenes_rendered"], 1)
            self.assertEqual(tools["render"]["partial_frames_rendered"], 3)
            self.assertEqual(tools["render"]["jobs_completed"], 1)
            self.assertEqual(tools["render"]["projects_count"], 3)

            self.assertEqual(tools["transcriber"]["dictation_count"], 1)
            self.assertEqual(tools["transcriber"]["dictation_words"], 42)
            self.assertEqual(tools["transcriber"]["telegram_count"], 1)

            self.assertEqual(tools["viewer"]["images_opened"], 2)
            self.assertEqual(tools["viewer"]["hdr_opened"], 2)
            self.assertEqual(tools["viewer"]["sequences_loaded"], 1)
            self.assertEqual(tools["viewer"]["sequence_frames_loaded"], 120)

            self.assertEqual(tools["converter"]["images_converted"], 5)
            self.assertEqual(tools["converter"]["bg_removed"], 2)
            self.assertEqual(tools["converter"]["videos_encoded"], 1)
            self.assertEqual(tools["converter"]["audio_converted"], 3)
            self.assertEqual(tools["converter"]["palettes_extracted"], 1)
            self.assertEqual(tools["converter"]["output_bytes"], 18_500_000)

            self.assertEqual(tools["upscaler"]["images_upscaled"], 4)
            self.assertAlmostEqual(tools["upscaler"]["output_megapixels"], 32.4, places=1)
            self.assertEqual(tools["upscaler"]["faces_restored"], 2)

            # Reset clears persistent counters and prevents legacy re-seeding
            reloaded.reset()
            reloaded.seed_transcriber_from_history(
                {"total_count": 99, "mic_count": 99, "file_count": 0, "total_words": 9999, "total_sec": 500.0, "top_lang": "RU"}
            )
            reloaded.seed_render_projects(12)
            after_reset = reloaded.get_snapshot()
            self.assertEqual(after_reset["total_count"], 0)
            self.assertEqual(after_reset["total_words"], 0)
            self.assertEqual(after_reset["top_lang"], "-")
            self.assertEqual(after_reset["tools"]["render"]["frames_rendered"], 0)
            self.assertEqual(after_reset["tools"]["render"]["projects_count"], 0)
            self.assertEqual(after_reset["tools"]["converter"]["images_converted"], 0)
            self.assertEqual(after_reset["tools"]["upscaler"]["images_upscaled"], 0)

    def test_one_time_seed_from_legacy_history_and_projects(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            stats_path = Path(tmp) / "stats.json"
            svc = StatsService(stats_file=stats_path)
            svc.seed_transcriber_from_history(
                {
                    "total_count": 6,
                    "mic_count": 4,
                    "file_count": 2,
                    "total_words": 480,
                    "total_sec": 215.5,
                    "language_counts": {"RU": 5, "EN": 1},
                }
            )
            svc.seed_render_projects(4)

            # Second seed call (or after reload) must be ignored
            reloaded = StatsService(stats_file=stats_path)
            reloaded.seed_transcriber_from_history(
                {"total_count": 100, "mic_count": 100, "file_count": 0, "total_words": 10000, "total_sec": 999.0}
            )
            reloaded.seed_render_projects(50)
            snap = reloaded.get_snapshot()
            self.assertEqual(snap["total_count"], 6)
            self.assertEqual(snap["mic_count"], 4)
            self.assertEqual(snap["file_count"], 2)
            self.assertEqual(snap["total_words"], 480)
            self.assertEqual(snap["top_lang"], "RU")
            self.assertEqual(snap["tools"]["render"]["projects_count"], 4)


class TestUIContracts(unittest.TestCase):
    def test_frontend_contains_power_popover_tab_reorder_and_pinned_stats(self) -> None:
        web_dir = config.BASE_DIR / "app" / "web"
        html = (web_dir / "index.html").read_text(encoding="utf-8")
        css = (web_dir / "styles.css").read_text(encoding="utf-8")
        js = (web_dir / "app.js").read_text(encoding="utf-8")

        # Global PC power button & popover
        self.assertIn('id="btn-power-menu"', html)
        self.assertIn('id="power-popover"', html)
        self.assertIn('data-power-action="shutdown"', html)
        self.assertIn('data-power-action="restart"', html)
        self.assertIn('data-power-action="sleep"', html)
        self.assertIn('id="input-power-hours"', html)
        self.assertIn('id="input-power-minutes"', html)

        # Pointer-based sliding topbar tabs (no HTML5 draggable="true" which freezes WebView2) & Settings order editor
        self.assertNotIn('draggable="true"', html)
        self.assertIn('id="tab-order-list"', html)
        self.assertIn("applyTabOrder", js)
        self.assertIn("bindTabDragReorder", js)
        self.assertIn("tab-sliding", css)

        # Pinned footer stats nav & multi-tool stats sections
        self.assertIn('class="settings-nav-footer"', html)
        self.assertIn('id="stats-sections"', html)
        self.assertIn(".settings-nav-footer", css)
        self.assertIn(".stats-tool-section", css)

        # Upscaler: Kandinsky is always Upscale ("Запустить апскейл"), only Neural Render SDXL is AI Filter
        up_js = (web_dir / "upscaler.js").read_text(encoding="utf-8")
        self.assertNotIn('data-up-fengine="kandinsky"', html)
        self.assertNotIn("1x Фильтр", up_js)
        self.assertIn('startLbl.textContent = isN ? "Применить ИИ-фильтр" : "Запустить апскейл"', up_js)


if __name__ == "__main__":
    unittest.main()
