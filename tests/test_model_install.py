import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from localforge.core.hf import HFModel, ModelFile
from localforge.ui.context import AppContext


class AutoInstallTests(unittest.TestCase):
    def test_auto_install_rejects_split_model_larger_than_free_disk(self):
        repo_id = "example/model"
        model = HFModel(id=repo_id, downloads=100)
        shards = [
            ModelFile(f"model-{index:05d}-of-00002.gguf", 2 * 1024**3, is_gguf=True)
            for index in (1, 2)
        ]
        hf = Mock()
        hf.search.return_value = ([model], None)
        hf.model_info.return_value = model
        hf.split_files.return_value = shards
        downloads = Mock()
        context = AppContext(
            config=SimpleNamespace(model_dir=Path("unused")),
            log=Mock(),
            hf=hf,
            profile=Mock(),
            runtime=Mock(),
            downloads=downloads,
            tools=Mock(),
            agent=Mock(),
        )

        with patch(
            "localforge.core.recommend.rank_model",
            return_value=[SimpleNamespace(score=1.0, file=shards[0], badge="good")],
        ), patch(
            "localforge.ui.context.shutil.disk_usage",
            return_value=SimpleNamespace(free=1024**3),
        ):
            with self.assertRaisesRegex(RuntimeError, "only 1.0 GB is free"):
                context.auto_install_best_model()

        downloads.start.assert_not_called()


if __name__ == "__main__":
    unittest.main()
