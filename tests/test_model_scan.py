"""Model discovery: GGUFs across folders and Ollama's on-disk store."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import requests

from localforge import config as app_config
from localforge.core import runtime as runtime_mod
from localforge.core.engines import EngineManager
from localforge.core.ollama_engine import OllamaEngine
from localforge.core.runtime import LlamaRuntime, scan_models


def _write(path: Path, size: int = 1024) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\0" * size)
    return path


class _Cfg:
    def __init__(self, **values) -> None:
        self.values = values

    def get(self, key, default=None):
        return self.values.get(key, default)


class GgufDiscoveryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="lf-scan-"))
        self.home = self.tmp / "home"
        self.default = self.tmp / "default-models"
        self.default.mkdir(parents=True)
        self._patches = [
            mock.patch.object(app_config, "MODELS_DIR", self.default),
            mock.patch.object(app_config, "ROOT", self.home),
            # Never reach into the real user profile's model stores.
            mock.patch.object(app_config, "known_model_roots", lambda: []),
        ]
        for patch in self._patches:
            patch.start()

    def tearDown(self) -> None:
        for patch in reversed(self._patches):
            patch.stop()

    def test_default_library_is_scanned_without_a_configured_folder(self):
        _write(self.default / "repo" / "model.gguf")
        entries = LlamaRuntime().list_models()
        self.assertEqual([e.name for e in entries], ["model.gguf"])

    def test_empty_or_dot_model_dir_falls_back_to_the_default_library(self):
        _write(self.default / "model.gguf")
        for value in (Path(""), Path("."), ""):
            runtime = LlamaRuntime(model_dir=value)
            names = [e.name for e in runtime.list_models()]
            self.assertEqual(names, ["model.gguf"], msg=f"model_dir={value!r}")

    def test_configured_folder_is_added_to_the_default_library(self):
        extra = self.tmp / "D-drive-models"
        _write(extra / "a.gguf")
        _write(self.default / "b.gguf")
        names = [e.name for e in LlamaRuntime(model_dir=extra).list_models()]
        self.assertEqual(sorted(names), ["a.gguf", "b.gguf"])

    def test_a_file_reached_through_two_roots_is_listed_once(self):
        # The default library sits inside the LocalForge home, so both roots
        # see the same file.
        _write(self.default / "model.gguf")
        entries = LlamaRuntime(model_dir=self.home).list_models()
        self.assertEqual(len(entries), 1)

    def test_partial_and_sharded_files(self):
        _write(self.default / "draft.gguf.part")
        _write(self.default / "big-00001-of-00002.gguf")
        _write(self.default / "big-00002-of-00002.gguf")
        names = [e.name for e in LlamaRuntime().list_models()]
        self.assertEqual(names, ["big-00001-of-00002.gguf"])

    def test_folder_of_the_last_model_is_scanned(self):
        old = self.tmp / "old-install" / "weights"
        last = _write(old / "keep.gguf")
        runtime = LlamaRuntime(
            model_dir=self.tmp / "missing",
            config=_Cfg(last_model=str(last), model_dir=str(self.tmp / "missing")),
        )
        names = [e.name for e in runtime.list_models()]
        self.assertEqual(names, ["keep.gguf"])

    def test_scan_models_accepts_extra_roots(self):
        a = self.tmp / "a"
        b = self.tmp / "b"
        _write(a / "one.gguf")
        _write(b / "two.gguf")
        found = scan_models(a, extra_roots=[b])
        self.assertEqual(sorted(p.name for p in found), ["one.gguf", "two.gguf"])

    def test_engine_manager_ignores_a_blank_model_dir(self):
        _write(self.default / "model.gguf")
        manager = EngineManager(config=_Cfg(model_dir="", engine="localforge"))
        names = [e.name for e in manager.list_models()]
        self.assertEqual(names, ["model.gguf"])


class KnownModelStoreTests(unittest.TestCase):
    def test_known_model_stores_of_other_local_apps_are_scanned(self):
        tmp = Path(tempfile.mkdtemp(prefix="lf-known-"))
        fake_home = tmp / "userhome"
        _write(fake_home / ".lmstudio" / "models" / "repo" / "lm.gguf")
        _write(fake_home / ".kiro" / "crew" / "models" / "kiro.gguf")
        default = tmp / "default"
        default.mkdir()
        with mock.patch.object(app_config, "MODELS_DIR", default), \
                mock.patch.object(app_config, "ROOT", tmp / "lfhome"), \
                mock.patch.object(Path, "home", return_value=fake_home):
            roots = app_config.known_model_roots()
            names = [e.name for e in LlamaRuntime().list_models()]
        self.assertEqual(len(roots), 2)
        self.assertEqual(sorted(names), ["kiro.gguf", "lm.gguf"])


class OllamaDiskScanTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="lf-ollama-"))
        self.manifest = (
            self.tmp / "manifests" / "registry.ollama.ai" / "library" / "qwen2.5" / "0.5b"
        )
        self.manifest.parent.mkdir(parents=True)
        self.manifest.write_text(json.dumps({
            "layers": [
                {"mediaType": "application/vnd.ollama.image.model",
                 "size": 397_000_000, "digest": "sha256:abc"},
                {"mediaType": "application/vnd.ollama.image.template",
                 "size": 1_000, "digest": "sha256:def"},
            ]
        }), encoding="utf-8")
        self._env = mock.patch.dict(os.environ, {"OLLAMA_MODELS": str(self.tmp)})
        self._env.start()

    def tearDown(self) -> None:
        self._env.stop()

    def test_models_are_listed_while_the_service_is_stopped(self):
        engine = OllamaEngine()
        engine._session = mock.Mock()
        engine._session.get.side_effect = requests.RequestException("down")
        entries = engine.list_models()
        self.assertEqual([e.id for e in entries], ["qwen2.5:0.5b"])
        self.assertEqual(entries[0].source, "ollama")
        self.assertAlmostEqual(entries[0].size_gb, 0.397, places=3)

    def test_custom_namespace_is_kept_in_the_name(self):
        custom = (
            self.tmp / "manifests" / "registry.ollama.ai" / "acme" / "coder" / "7b"
        )
        custom.parent.mkdir(parents=True)
        custom.write_text(json.dumps({
            "layers": [{"mediaType": "application/vnd.ollama.image.model",
                        "size": 1_000_000_000}]
        }), encoding="utf-8")
        engine = OllamaEngine()
        engine._session = mock.Mock()
        engine._session.get.side_effect = requests.RequestException("down")
        ids = [e.id for e in engine.list_models()]
        self.assertIn("acme/coder:7b", ids)

    def test_api_results_and_disk_models_are_merged(self):
        class Resp:
            ok = True

            @staticmethod
            def json():
                return {"models": [
                    {"name": "qwen2.5:0.5b", "size": 397_000_000},
                ]}

        engine = OllamaEngine()
        engine._session = mock.Mock()
        engine._session.get.return_value = Resp()
        entries = engine.list_models()
        self.assertEqual([e.id for e in entries], ["qwen2.5:0.5b"])

    def test_broken_manifest_is_skipped(self):
        bad = self.tmp / "manifests" / "registry.ollama.ai" / "library" / "bad" / "1b"
        bad.parent.mkdir(parents=True)
        bad.write_text("{not json", encoding="utf-8")
        engine = OllamaEngine()
        engine._session = mock.Mock()
        engine._session.get.side_effect = requests.RequestException("down")
        self.assertEqual([e.id for e in engine.list_models()], ["qwen2.5:0.5b"])


class ConfigModelDirTests(unittest.TestCase):
    def test_blank_or_dot_model_dir_resolves_to_the_default_library(self):
        tmp = Path(tempfile.mkdtemp(prefix="lf-cfg-"))
        default = tmp / "default-models"
        default.mkdir()
        with mock.patch.object(app_config, "MODELS_DIR", default):
            for value in ("", ".", "   "):
                cfg = app_config.Config(path=tmp / "config.json")
                cfg.set("model_dir", value)
                self.assertEqual(cfg.model_dir, default, msg=f"model_dir={value!r}")

    def test_custom_model_dir_is_created(self):
        tmp = Path(tempfile.mkdtemp(prefix="lf-cfg-"))
        custom = tmp / "my-models"
        cfg = app_config.Config(path=tmp / "config.json")
        cfg.set("model_dir", str(custom))
        self.assertEqual(cfg.model_dir, custom)
        self.assertTrue(custom.is_dir())


if __name__ == "__main__":
    unittest.main()
