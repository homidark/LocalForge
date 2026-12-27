"""Settings -> Account tab (headless): guest default and sign-in state."""

from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("LOCALFORGE_EDITION", "full")

try:
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication, QTabWidget

    from localforge import features
    from localforge.account import Account, AccountStore
    from localforge.config import Config
    from localforge.ui.panels.dialogs import SettingsDialog

    HAVE_QT = True
except Exception:  # pragma: no cover - Qt is optional in headless CI
    HAVE_QT = False


class FakeCtx:
    def __init__(self, config):
        self.config = config

    def set_admin(self, value):
        pass

    def set_control(self, value):
        pass

    def set_token(self, value):
        pass


def make_store() -> AccountStore:
    return AccountStore(Path(tempfile.mkdtemp(prefix="lf-account-ui-")) / "account.dat")


@unittest.skipUnless(HAVE_QT, "PySide6 is not available")
class AccountUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def make_dialog(self, store=None):
        config = Config(Path(tempfile.mkdtemp(prefix="lf-account-cfg-")) / "config.json")
        dialog = SettingsDialog(FakeCtx(config), account_store=store or make_store())
        dialog.show()
        return dialog

    def test_guest_is_the_default(self):
        dialog = self.make_dialog()
        self.assertIn("Guest profile", dialog.account_state.text())
        self.assertFalse(dialog.account_signin_btn.isHidden())
        self.assertTrue(dialog.account_signout_btn.isHidden())

    def test_saved_account_is_shown(self):
        store = make_store()
        store.save(Account(sub="1", email="user@example.com", name="Real User"))
        dialog = self.make_dialog(store)
        self.assertEqual(dialog.account_state.text(), "Real User")
        self.assertIn("user@example.com", dialog.account_detail.text())
        self.assertTrue(dialog.account_signin_btn.isHidden())
        self.assertFalse(dialog.account_signout_btn.isHidden())

    def test_signed_in_callback_saves_the_session(self):
        store = make_store()
        dialog = self.make_dialog(store)
        dialog._google_signed_in(
            Account(sub="2", email="new@example.com", name="New Person")
        )
        self.assertEqual(store.load().email, "new@example.com")
        self.assertEqual(dialog.account_state.text(), "New Person")
        self.assertIn("Signed in as new@example.com", dialog.account_status.text())

    def test_failure_reenables_the_button(self):
        dialog = self.make_dialog()
        dialog.account_signin_btn.setEnabled(False)
        dialog._google_sign_in_failed("AccountError: timed out")
        self.assertTrue(dialog.account_signin_btn.isEnabled())
        self.assertIn("timed out", dialog.account_status.text())

    def test_retro_edition_has_no_account_tab(self):
        original = features.ACCOUNT
        features.ACCOUNT = False
        try:
            dialog = self.make_dialog()
            tabs = dialog.findChild(QTabWidget)
            titles = [tabs.tabText(i) for i in range(tabs.count())]
            self.assertNotIn("ACCOUNT", titles)
            self.assertFalse(hasattr(dialog, "account_state"))
        finally:
            features.ACCOUNT = original

    def test_github_button_is_offered_to_guests(self):
        dialog = self.make_dialog()
        self.assertFalse(dialog.account_github_btn.isHidden())

    def test_github_device_code_is_displayed(self):
        dialog = self.make_dialog()
        dialog._github_code_ready(
            "ABCD-1234", "https://github.com/login/device?user_code=ABCD-1234"
        )
        self.assertIn("ABCD-1234", dialog.account_device.text())
        self.assertFalse(dialog.account_device.isHidden())
        self.assertFalse(dialog.account_device_row.isHidden())

    def test_github_callback_saves_the_provider(self):
        store = make_store()
        dialog = self.make_dialog(store)
        dialog._github_signed_in(
            Account(sub="9", email="octo@example.com", name="Octo Cat",
                    provider="github")
        )
        self.assertEqual(store.load().provider, "github")
        self.assertEqual(dialog.account_state.text(), "Octo Cat")
        self.assertIn("GitHub", dialog.account_detail.text())
        self.assertIn("Signed in as octo@example.com", dialog.account_status.text())

    def test_settings_dialog_opens_a_named_tab(self):
        dialog = self.make_dialog()
        self.assertTrue(dialog.show_tab("CLOUD"))
        tabs = dialog.findChild(QTabWidget)
        self.assertEqual(tabs.tabText(tabs.currentIndex()), "CLOUD")

    def test_account_chip_shows_guest_and_profile(self):
        from PySide6.QtTest import QTest

        from localforge.ui.panels.explorer import AccountChip

        chip = AccountChip()
        chip.set_profile("Guest profile · admin",
                         "sign in with Google or GitHub · optional")
        self.assertIn("Guest", chip.name.text())
        self.assertEqual(chip.avatar.text(), "G")

        chip.set_profile("Minhbao Lê", "minh@example.com", "Minhbao Lê")
        self.assertEqual(chip.name.text(), "Minhbao Lê")
        self.assertEqual(chip.detail.text(), "minh@example.com")
        self.assertEqual(chip.avatar.text(), "M")

        clicked: list[bool] = []
        chip.clicked.connect(lambda: clicked.append(True))
        QTest.mouseClick(chip, Qt.LeftButton)
        self.assertTrue(clicked)


if __name__ == "__main__":
    unittest.main()
