import unittest
from unittest.mock import patch

from localforge.core.hf import HFClient, HFError, HFModel, ModelFile


class SplitGgufTests(unittest.TestCase):
    repo_id = "example/model"
    selected = ModelFile(
        name="model-IQ1_M-00001-of-00003.gguf",
        size=1,
        quant="IQ1_M",
        is_gguf=True,
    )

    def test_split_files_returns_every_shard_in_order(self):
        info = HFModel(
            id=self.repo_id,
            files=[
                ModelFile(f"model-IQ1_M-{index:05d}-of-00003.gguf", index, is_gguf=True)
                for index in (3, 1, 2)
            ],
        )
        client = HFClient()
        with patch.object(client, "model_info", return_value=info):
            shards = client.split_files(self.repo_id, self.selected)

        self.assertEqual(
            [shard.name for shard in shards],
            [
                "model-IQ1_M-00001-of-00003.gguf",
                "model-IQ1_M-00002-of-00003.gguf",
                "model-IQ1_M-00003-of-00003.gguf",
            ],
        )

    def test_split_files_rejects_incomplete_hub_metadata(self):
        info = HFModel(
            id=self.repo_id,
            files=[
                ModelFile(f"model-IQ1_M-{index:05d}-of-00003.gguf", index, is_gguf=True)
                for index in (1, 3)
            ],
        )
        client = HFClient()
        with patch.object(client, "model_info", return_value=info):
            with self.assertRaisesRegex(HFError, "00002-of-00003.gguf"):
                client.split_files(self.repo_id, self.selected)


if __name__ == "__main__":
    unittest.main()
