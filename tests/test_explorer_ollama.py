"""Hub Explorer Ollama download behaviour (headless)."""

from __future__ import annotations

import os
import unittest
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("LOCALFORGE_EDITION", "full")

try:
    from PySide6.QtWidgets import QApplication

    from localforge.core.hardware import HardwareProfile
    from localforge.core.hf import HFModel, ModelFile
    from localforge.ui.panels.explorer import ExplorerPanel

    HAVE_QT = True
except Exception:  # pragma: no cover - Qt is optional in headless CI
    HAVE_QT = False


class _FakeConfig:
    def __init__(self, download_type="hf"):
        self.data = {"download_type": download_type}

    def get(self, key, default=None):
        return self.data.get(key, default)

    def set(self, key, value):
        self.data[key] = value


class _FakeLog:
    def info(self, *_args, **_kwargs):
        pass

    def warn(self, *_args, **_kwargs):
        pass

    def error(self, *_args, **_kwargs):
        pass


class _FakeHF:
    def __init__(self):
        self.search_calls = []
        self.info_calls = []
        self.model = HFModel(
            id="org/demo-GGUF",
            downloads=1234,
            likes=56,
            params_b=1.5,
            license="apache-2.0",
        )

    def search(self, query, *, sort="downloads", limit=40):
        self.search_calls.append((query, sort, limit))
        return [self.model], None

    def model_info(self, repo_id):
        self.info_calls.append(repo_id)
        return HFModel(
            id=repo_id,
            downloads=self.model.downloads,
            likes=self.model.likes,
            params_b=1.5,
            license="apache-2.0",
            files=[
                ModelFile(
                    name="demo-Q4_K_M.gguf",
                    size=1_000_000_000,
                    quant="Q4_K_M",
                    is_gguf=True,
                )
            ],
        )


class _FakeOllama:
    def __init__(self):
        self.pulled = []
        self.service_calls = 0

    def ensure_service(self):
        self.service_calls += 1

    def install_model(self, model_id, on_progress=None, cancel=None):
        self.pulled.append(model_id)
        if on_progress:
            on_progress(f"pulling {model_id}", 0.0)

    def list_models(self):
        return []


class _FakeRuntime:
    name = "localforge"
    label = "LOCALFORGE"

    def __init__(self):
        self._engines = {"ollama": _FakeOllama()}
        self.llama = SimpleNamespace(list_models=lambda: [])


class _FakeCtx:
    def __init__(self, download_type="hf"):
        self.config = _FakeConfig(download_type)
        self.log = _FakeLog()
        self.profile_version = 0
        self.profile = HardwareProfile(
            ram_total_gb=16.0,
            ram_bandwidth_gbs=20.0,
            fast_budget_gb=0.0,
            max_budget_gb=16.0,
            disk_free_gb=100.0,
        )
        self.hf = _FakeHF()
        self.runtime = _FakeRuntime()
        self.downloads = SimpleNamespace(start=lambda **_kwargs: None)

    def installed_models(self):
        return []


@unittest.skipUnless(HAVE_QT, "PySide6 is not available")
class ExplorerOllamaDownloadTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    @staticmethod
    def _run_now(fn, on_done=None, on_error=None, parent=None):
        try:
            result = fn()
        except Exception as exc:  # mirror run_async's failure path
            if on_error:
                on_error(f"{type(exc).__name__}: {exc}")
        else:
            if on_done:
                on_done(result)
        return None

    def make_panel(self, download_type="hf"):
        ctx = _FakeCtx(download_type)
        with mock.patch(
            "localforge.ui.panels.explorer.run_async", side_effect=self._run_now
        ):
            panel = ExplorerPanel(ctx)
        return panel, ctx

    def select_first_model(self, panel):
        panel.table.selectRow(0)
        self.assertIsNotNone(panel.current)

    def set_download_kind(self, panel, kind):
        index = panel.dl_kind.findData(kind)
        self.assertGreaterEqual(index, 0)
        panel.dl_kind.setCurrentIndex(index)

    def test_switching_to_ollama_refreshes_hugging_face_and_shows_pull_command(self):
        panel, ctx = self.make_panel()
        panel.search.setText("qwen")
        with mock.patch(
            "localforge.ui.panels.explorer.run_async", side_effect=self._run_now
        ):
            panel.do_search()
            self.select_first_model(panel)
        self.assertEqual(len(ctx.hf.search_calls), 1)
        self.assertEqual(ctx.hf.info_calls, ["org/demo-GGUF"])
        self.assertTrue(panel.pull_cmd.isHidden())

        with mock.patch(
            "localforge.ui.panels.explorer.run_async", side_effect=self._run_now
        ):
            self.set_download_kind(panel, "ollama")

        self.assertEqual(ctx.config.get("download_type"), "ollama")
        self.assertEqual(len(ctx.hf.search_calls), 2)
        self.assertEqual(ctx.hf.search_calls[-1][0], "qwen")
        self.assertEqual(ctx.hf.info_calls, ["org/demo-GGUF", "org/demo-GGUF"])
        self.assertFalse(panel.pull_cmd.isHidden())
        self.assertEqual(
            panel.pull_cmd.text(),
            "ollama pull hf.co/org/demo-GGUF:Q4_K_M",
        )
        self.assertEqual(panel.download_btn.text(), "PULL")

    def test_pull_command_placeholder_without_a_selection(self):
        panel, ctx = self.make_panel()
        with mock.patch(
            "localforge.ui.panels.explorer.run_async", side_effect=self._run_now
        ):
            self.set_download_kind(panel, "ollama")
        self.assertEqual(len(ctx.hf.search_calls), 1)
        self.assertFalse(panel.pull_cmd.isHidden())
        self.assertEqual(panel.pull_cmd.text(), "ollama pull [model id]")

    def test_hf_filter_never_shows_or_runs_ollama_pull(self):
        panel, ctx = self.make_panel()
        with mock.patch(
            "localforge.ui.panels.explorer.run_async", side_effect=self._run_now
        ):
            self.set_download_kind(panel, "ollama")
        search_count = len(ctx.hf.search_calls)
        with mock.patch(
            "localforge.ui.panels.explorer.run_async", side_effect=self._run_now
        ):
            self.set_download_kind(panel, "hf")
        self.assertEqual(ctx.config.get("download_type"), "hf")
        self.assertTrue(panel.pull_cmd.isHidden())
        self.assertNotIn("ollama pull", panel.pull_cmd.text())
        self.assertEqual(panel.download_btn.text(), "DOWNLOAD")
        self.assertEqual(len(ctx.hf.search_calls), search_count)

    def test_ollama_download_pulls_hf_tag_and_reports_command(self):
        panel, ctx = self.make_panel()
        with mock.patch(
            "localforge.ui.panels.explorer.run_async", side_effect=self._run_now
        ):
            panel.do_search()
            self.select_first_model(panel)
            self.set_download_kind(panel, "ollama")
        statuses = []
        panel.status_message.connect(statuses.append)
        fit = panel.fits[0]
        with mock.patch(
            "localforge.ui.panels.explorer.run_async", side_effect=self._run_now
        ):
            panel.download(panel.current.id, fit.file)
        ollama = ctx.runtime._engines["ollama"]
        self.assertEqual(ollama.service_calls, 1)
        self.assertEqual(ollama.pulled, ["hf.co/org/demo-GGUF:Q4_K_M"])
        self.assertIn("ollama pull hf.co/org/demo-GGUF:Q4_K_M", statuses)


if __name__ == "__main__":
    unittest.main()
