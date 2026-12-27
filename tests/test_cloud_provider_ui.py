"""Settings -> Cloud tab behaviour for provider detection (headless)."""

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("LOCALFORGE_EDITION", "full")

try:
    from PySide6.QtWidgets import QApplication

    from localforge.config import Config
    from localforge.core import providers
    from localforge.ui.panels.dialogs import SettingsDialog

    HAVE_QT = True
except Exception:  # pragma: no cover - Qt is optional in headless CI
    HAVE_QT = False


class FakeCtx:
    """The Settings dialog only touches config + three setters."""

    def __init__(self, config):
        self.config = config

    def set_admin(self, value):
        pass

    def set_control(self, value):
        pass

    def set_token(self, value):
        pass


@unittest.skipUnless(HAVE_QT, "PySide6 is not available")
class CloudProviderUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def make_dialog(self, config=None):
        import tempfile
        from pathlib import Path

        if config is None:
            profile = Path(tempfile.mkdtemp(prefix="lf-provider-ui-"))
            config = Config(profile / "config.json")
        dialog = SettingsDialog(FakeCtx(config))
        dialog.show()
        return dialog, config

    def test_openrouter_key_fills_the_openrouter_url(self):
        dialog, _config = self.make_dialog()
        dialog.cloud_api_key.setText("sk-or-v1-9f8e7d6c5b4a39281706f5e4d3c2b1a0")
        self.assertEqual(
            dialog.cloud_base_url.text().strip(),
            "https://openrouter.ai/api/v1",
        )
        self.assertIn("OpenRouter", dialog.cloud_key_hint.text())

    def test_openai_style_key_fills_the_openai_url(self):
        dialog, _config = self.make_dialog()
        dialog.cloud_api_key.setText("sk-proj-abc123")
        self.assertEqual(
            dialog.cloud_base_url.text().strip(),
            "https://api.openai.com/v1",
        )

    def test_unknown_key_keeps_a_manual_url(self):
        dialog, _config = self.make_dialog()
        dialog.cloud_base_url.setText("https://gateway.internal/v1")
        dialog.cloud_api_key.setText("my-provider.token_42")
        self.assertEqual(
            dialog.cloud_base_url.text().strip(),
            "https://gateway.internal/v1",
        )
        self.assertIn("Unknown key format", dialog.cloud_key_hint.text())

    def test_unknown_key_never_breaks_the_dialog(self):
        dialog, _config = self.make_dialog()
        dialog.cloud_api_key.setText("!!! not a key at all !!!")
        self.assertEqual(dialog.cloud_api_key.text(), "!!! not a key at all !!!")

    def test_choosing_a_provider_fills_its_url(self):
        dialog, _config = self.make_dialog()
        index = dialog.cloud_provider.findData("deepseek")
        self.assertGreaterEqual(index, 0)
        dialog.cloud_provider.setCurrentIndex(index)
        self.assertEqual(
            dialog.cloud_base_url.text().strip(),
            "https://api.deepseek.com/v1",
        )

    def test_provider_and_key_are_saved(self):
        dialog, config = self.make_dialog()
        dialog.cloud_api_key.setText("sk-or-v1-abcdef")
        dialog.cloud_model.setText("some/model")
        dialog._save()
        self.assertEqual(config.get("cloud_api_key"), "sk-or-v1-abcdef")
        self.assertEqual(config.get("cloud_base_url"), "https://openrouter.ai/api/v1")
        self.assertEqual(config.get("cloud_provider"), "auto")
        self.assertEqual(config.get("cloud_model"), "some/model")

    def test_saved_provider_is_restored(self):
        import tempfile
        from pathlib import Path

        profile = Path(tempfile.mkdtemp(prefix="lf-provider-restore-"))
        config = Config(profile / "config.json")
        config.set("cloud_provider", "deepseek")
        config.set("cloud_base_url", "https://api.deepseek.com/v1")
        config.set("cloud_api_key", "sk-deepseek")
        dialog, _config = self.make_dialog(config)
        self.assertEqual(dialog.cloud_provider.currentData(), "deepseek")
        self.assertEqual(
            dialog.cloud_base_url.text().strip(),
            "https://api.deepseek.com/v1",
        )

    def test_hand_edited_url_restores_as_custom(self):
        import tempfile
        from pathlib import Path

        profile = Path(tempfile.mkdtemp(prefix="lf-provider-custom-"))
        config = Config(profile / "config.json")
        config.set("cloud_provider", "deepseek")
        config.set("cloud_base_url", "https://my.gateway.example/v1")
        config.set("cloud_api_key", "sk-deepseek")
        dialog, _config = self.make_dialog(config)
        self.assertEqual(dialog.cloud_provider.currentData(), "custom")
        self.assertEqual(
            dialog.cloud_base_url.text().strip(),
            "https://my.gateway.example/v1",
        )


if __name__ == "__main__":
    unittest.main()
