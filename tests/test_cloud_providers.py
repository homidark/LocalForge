"""Provider detection and API-key format support for the cloud engine."""

import unittest

from localforge.core import providers
from localforge.core.cloud_engine import CloudEngine


class FakeConfig:
    def __init__(self, values):
        self.values = values

    def get(self, key, default=None):
        return self.values.get(key, default)


class ProviderDetectionTests(unittest.TestCase):
    def test_openrouter_key_is_recognised(self):
        provider = providers.detect_provider(
            "sk-or-v1-9f8e7d6c5b4a39281706f5e4d3c2b1a0"
        )
        self.assertIsNotNone(provider)
        self.assertEqual(provider.id, "openrouter")
        self.assertEqual(provider.base_url, "https://openrouter.ai/api/v1")

    def test_openai_style_key_is_recognised(self):
        provider = providers.detect_provider("sk-proj-abc123DEF456")
        self.assertIsNotNone(provider)
        self.assertEqual(provider.id, "openai")
        self.assertEqual(provider.base_url, "https://api.openai.com/v1")

    def test_shared_sk_prefix_is_a_guess(self):
        provider = providers.detect_provider("sk-abc123")
        self.assertIsNotNone(provider)
        self.assertTrue(provider.guess)
        self.assertEqual(provider.base_url, "https://api.openai.com/v1")

    def test_unknown_key_format_has_no_url(self):
        self.assertIsNone(providers.detect_provider("my-provider.token_42"))
        self.assertEqual(providers.base_url_for_key("my-provider.token_42"), "")
        self.assertIn("Unknown key format", providers.describe_key("my-provider.token_42"))

    def test_empty_key_is_not_a_provider(self):
        self.assertIsNone(providers.detect_provider(""))
        self.assertIsNone(providers.detect_provider("   "))
        self.assertEqual(providers.base_url_for_key(""), "")

    def test_surrounding_whitespace_is_ignored(self):
        provider = providers.detect_provider("   sk-or-v1-padded-key   ")
        self.assertIsNotNone(provider)
        self.assertEqual(provider.id, "openrouter")

    def test_other_provider_formats(self):
        cases = {
            "sk-ant-api03-Xy9": "anthropic",
            "gsk_abc123": "groq",
            "csk-abc123": "cerebras",
            "nvapi-abc123": "nvidia",
            "AIzaSyD-fake": "google",
        }
        for key, expected in cases.items():
            provider = providers.detect_provider(key)
            self.assertIsNotNone(provider, key)
            self.assertEqual(provider.id, expected, key)

    def test_every_provider_id_is_unique_and_known(self):
        ids = [p.id for p in providers.PROVIDERS]
        self.assertEqual(len(ids), len(set(ids)))
        for provider_id in ids:
            self.assertIsNotNone(providers.provider_by_id(provider_id))


class CloudEngineProviderTests(unittest.TestCase):
    def test_engine_fills_openrouter_url_from_the_key(self):
        engine = CloudEngine(FakeConfig({
            "cloud_base_url": "",
            "cloud_api_key": "sk-or-v1-abcdef",
            "cloud_model": "model-x",
        }))
        base_url, api_key, model = engine._settings()
        self.assertEqual(base_url, "https://openrouter.ai/api/v1")
        self.assertEqual(api_key, "sk-or-v1-abcdef")
        self.assertEqual(model, "model-x")

    def test_engine_fills_openai_url_from_an_sk_key(self):
        engine = CloudEngine(FakeConfig({
            "cloud_base_url": "",
            "cloud_api_key": "sk-abc123",
            "cloud_model": "model-x",
        }))
        base_url, _key, _model = engine._settings()
        self.assertEqual(base_url, "https://api.openai.com/v1")

    def test_engine_uses_the_configured_provider_for_an_unknown_key(self):
        engine = CloudEngine(FakeConfig({
            "cloud_base_url": "",
            "cloud_api_key": "token-42",
            "cloud_provider": "deepseek",
            "cloud_model": "model-x",
        }))
        base_url, _key, _model = engine._settings()
        self.assertEqual(base_url, "https://api.deepseek.com/v1")

    def test_engine_keeps_a_manual_url_over_the_detected_one(self):
        engine = CloudEngine(FakeConfig({
            "cloud_base_url": "https://gateway.internal/v1",
            "cloud_api_key": "sk-or-v1-abcdef",
            "cloud_model": "model-x",
        }))
        base_url, _key, _model = engine._settings()
        self.assertEqual(base_url, "https://gateway.internal/v1")

    def test_unknown_key_without_a_url_reports_a_clear_error(self):
        engine = CloudEngine(FakeConfig({
            "cloud_base_url": "",
            "cloud_api_key": "token-42",
            "cloud_model": "model-x",
        }))
        with self.assertRaisesRegex(RuntimeError, "no API base URL is known"):
            engine._settings()

    def test_scan_models_uses_the_key_format_when_no_url_is_given(self):
        import localforge.core.cloud_engine as cloud_engine

        calls = []

        class FakeResponse:
            status_code = 200

            def json(self):
                return {"data": [{"id": "model-a"}]}

        def fake_get(url, **kwargs):
            calls.append((url, kwargs.get("headers") or {}))
            return FakeResponse()

        original = cloud_engine.requests.get
        cloud_engine.requests.get = fake_get
        try:
            models = CloudEngine.scan_models("", "sk-or-v1-abcdef")
        finally:
            cloud_engine.requests.get = original
        self.assertEqual(models, ["model-a"])
        # The first call carries the key; the second one repeats the request
        # without it to find out whether this provider needs a credential.
        url, headers = calls[0]
        self.assertEqual(url, "https://openrouter.ai/api/v1/models")
        self.assertEqual(headers["Authorization"], "Bearer sk-or-v1-abcdef")

    def test_unknown_key_is_sent_verbatim(self):
        import localforge.core.cloud_engine as cloud_engine

        calls = []

        class FakeResponse:
            status_code = 200

            def json(self):
                return {"data": [{"id": "model-a"}]}

        def fake_get(url, **kwargs):
            calls.append((url, kwargs.get("headers") or {}))
            return FakeResponse()

        original = cloud_engine.requests.get
        cloud_engine.requests.get = fake_get
        try:
            CloudEngine.scan_models("https://gateway.internal/v1", "my-provider.token_42")
        finally:
            cloud_engine.requests.get = original
        url, headers = calls[0]
        self.assertEqual(url, "https://gateway.internal/v1/models")
        self.assertEqual(
            headers["Authorization"], "Bearer my-provider.token_42"
        )


if __name__ == "__main__":
    unittest.main()
