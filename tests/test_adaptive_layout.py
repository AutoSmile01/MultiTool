from __future__ import annotations

import re
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from app import config
from app.api import MultiToolAPI
from app.render_domain import sanitize_settings_patch

ROOT = Path(__file__).resolve().parent.parent
WEB_DIR = ROOT / "app" / "web"

LAYOUT_KEYS = (
    "sidebar_width",
    "sidebar_collapsed",
    "settings_nav_width",
    "conv_split_ratio",
    "render_log_height",
    "up_preview_height",
    "up_models_height",
)


class AdaptiveLayoutSettingsTests(unittest.TestCase):
    def test_layout_defaults_present(self) -> None:
        for key in LAYOUT_KEYS:
            self.assertIn(key, config.DEFAULT_SETTINGS)
        self.assertEqual(config.DEFAULT_SETTINGS["sidebar_width"], 272)
        self.assertFalse(config.DEFAULT_SETTINGS["sidebar_collapsed"])

    def test_layout_values_are_clamped(self) -> None:
        clean = sanitize_settings_patch(
            {
                "sidebar_width": 5000,
                "settings_nav_width": 10,
                "conv_split_ratio": 0.99,
                "render_log_height": 1,
                "up_preview_height": 99999,
                "up_models_height": 0,
                "sidebar_collapsed": "true",
            }
        )
        self.assertEqual(clean["sidebar_width"], 560)
        self.assertEqual(clean["settings_nav_width"], 150)
        self.assertEqual(clean["conv_split_ratio"], 0.72)
        self.assertEqual(clean["render_log_height"], 110)
        self.assertEqual(clean["up_preview_height"], 680)
        self.assertEqual(clean["up_models_height"], 130)
        self.assertIs(clean["sidebar_collapsed"], True)

        low = sanitize_settings_patch({"sidebar_width": 10, "conv_split_ratio": 0.01})
        self.assertEqual(low["sidebar_width"], 190)
        self.assertEqual(low["conv_split_ratio"], 0.30)

    def test_layout_rejects_invalid_types(self) -> None:
        clean = sanitize_settings_patch(
            {
                "sidebar_width": True,
                "render_log_height": "abc",
                "conv_split_ratio": float("nan"),
                "up_preview_height": None,
            }
        )
        for key in ("sidebar_width", "render_log_height", "conv_split_ratio", "up_preview_height"):
            self.assertNotIn(key, clean)

    def test_reset_window_size_restores_layout(self) -> None:
        fake = SimpleNamespace(_window=None, update_settings=mock.MagicMock())
        res = MultiToolAPI.reset_window_size(fake)  # type: ignore[arg-type]
        self.assertFalse(res["ok"])
        patch = fake.update_settings.call_args[0][0]
        for key in LAYOUT_KEYS:
            self.assertEqual(patch[key], config.DEFAULT_SETTINGS[key])

        win = mock.MagicMock()
        fake2 = SimpleNamespace(_window=win, update_settings=mock.MagicMock())
        self.assertTrue(MultiToolAPI.reset_window_size(fake2)["ok"])  # type: ignore[arg-type]
        win.resize.assert_called_once_with(1240, 820)


class StaticUiIntegrityTests(unittest.TestCase):
    def setUp(self) -> None:
        self.html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
        self.css = (WEB_DIR / "styles.css").read_text(encoding="utf-8")

    def test_no_duplicate_ids(self) -> None:
        ids = re.findall(r'\bid="([^"]+)"', self.html)
        dupes = sorted({i for i in ids if ids.count(i) > 1})
        self.assertEqual(dupes, [])

    def test_resizers_and_toggle_exist(self) -> None:
        for el_id in (
            "btn-toggle-sidebar",
            "sidebar-resizer",
            "settings-nav-resizer",
            "render-log-resizer",
            "up-preview-resizer",
            "up-sidebar-resizer",
        ):
            self.assertIn(f'id="{el_id}"', self.html)
        self.assertEqual(self.html.count("conv-split-resizer"), 3)

    def test_required_css_classes_defined(self) -> None:
        for cls in ("checkbox-row", "q-val", "sidebar-action-row", "panel-resizer", "panel-resizer-x", "panel-resizer-y", "sidebar-collapsed"):
            self.assertRegex(self.css, rf"\.{re.escape(cls)}\b")

    def test_no_long_dashes_or_emoji_in_ui(self) -> None:
        emoji_re = re.compile("[\U0001F300-\U0001FAFF\u2600-\u26FF\u2700-\u27BF]")
        for path in [WEB_DIR / "index.html", *WEB_DIR.glob("*.js")]:
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("\u2014", text, f"long dash in {path.name}")
            self.assertIsNone(emoji_re.search(text), f"emoji in {path.name}")


if __name__ == "__main__":
    unittest.main()
