import json
import unittest
from unittest.mock import patch

from localforge.core.cloud_engine import CloudEngine


class FakeConfig:
    def __init__(self, values):
        self.values = values

    def get(self, key, default=None):
        return self.values.get(key, default)


class FakeResponse:
    status_code = 200
    text = ""

    def __init__(self, lines):
        self.lines = lines

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def iter_lines(self, decode_unicode=True):
        return iter(self.lines)


class FakeSession:
    def __init__(self, response):
        self.response = response
        self.request = None

    def post(self, url, **kwargs):
        self.request = (url, kwargs)
        return self.response


class FakeModelResponse:
    def __init__(self, status_code, payload):
        self.status_code = status_code
        self.payload = payload

    def json(self):
        return self.payload


class CloudEngineTests(unittest.TestCase):
    def make_engine(self, response):
        config = FakeConfig({
            "cloud_base_url": "https://api.example.test/v1/",
            "cloud_api_key": "test-key",
            "cloud_model": "sample-model",
        })
        engine = CloudEngine(config)
        engine._session = FakeSession(response)
        engine.start("sample-model")
        return engine

    def test_streams_text_and_tool_call_to_openai_compatible_endpoint(self):
        chunks = [
            {"choices": [{"delta": {"content": "Hello"}}]},
            {"choices": [{"delta": {"tool_calls": [
                {"index": 0, "id": "call_1", "function": {
                    "name": "read_file", "arguments": "{\"path\":"
                }},
            ]}}]},
            {"choices": [{"delta": {"tool_calls": [
                {"index": 0, "function": {"arguments": "\"a.txt\"}"}},
            ]}, "finish_reason": "tool_calls"}]},
            {"choices": [], "usage": {"prompt_tokens": 2, "completion_tokens": 1}},
        ]
        lines = [f"data: {json.dumps(item)}".encode() for item in chunks]
        lines.append(b"data: [DONE]")
        engine = self.make_engine(FakeResponse(lines))

        events = list(engine.stream_chat(
            [{"role": "user", "content": "hi"}],
            sampling={"temperature": 0.3, "max_tokens": 80},
            tools=[{"type": "function"}],
        ))

        url, request = engine._session.request
        self.assertEqual(url, "https://api.example.test/v1/chat/completions")
        self.assertEqual(request["headers"]["Authorization"], "Bearer test-key")
        self.assertEqual(request["json"]["model"], "sample-model")
        self.assertEqual(request["json"]["max_tokens"], 80)
        self.assertEqual(events[0], {"type": "delta", "text": "Hello"})
        self.assertEqual(events[-1]["tool_calls"], [{
            "id": "call_1",
            "name": "read_file",
            "arguments": "{\"path\":\"a.txt\"}",
        }])
        self.assertEqual(events[-1]["usage"]["prompt_tokens"], 2)

    def test_rejects_missing_cloud_configuration(self):
        engine = CloudEngine(FakeConfig({"cloud_base_url": "", "cloud_model": ""}))
        with self.assertRaisesRegex(RuntimeError, "valid HTTP or HTTPS"):
            engine.start("model")

    def test_keyless_compatible_provider_sends_no_authorization_header(self):
        response = FakeResponse([b"data: [DONE]"])
        config = FakeConfig({
            "cloud_base_url": "https://provider.example/v1/chat/completions",
            "cloud_api_key": "",
            "cloud_model": "model-x",
        })
        engine = CloudEngine(config)
        engine._session = FakeSession(response)
        engine.start("model-x")

        list(engine.stream_chat(
            [{"role": "user", "content": "hello"}],
            sampling={},
        ))

        url, request = engine._session.request
        self.assertEqual(url, "https://provider.example/v1/chat/completions")
        self.assertNotIn("Authorization", request["headers"])

    @patch("localforge.core.cloud_engine.requests.get")
    def test_scans_full_catalog_using_any_bearer_key_prefix(self, get):
        catalog = FakeModelResponse(200, {
            "data": [
                {"id": "model-a"},
                {"id": "model-b"},
                {"id": "model-a"},
            ],
        })
        # The scan asks twice: once with the key, once without it, to find out
        # whether this provider publishes its catalog to everyone.
        get.side_effect = [catalog, FakeModelResponse(401, {})]

        models = CloudEngine.scan_models(
            "https://openrouter.example/api/v1/chat/completions", "sk-or-test"
        )

        self.assertEqual(models, ["model-a", "model-b"])
        first, second = get.call_args_list
        self.assertEqual(first.args[0], "https://openrouter.example/api/v1/models")
        self.assertEqual(first.kwargs["headers"], {
            "Accept": "application/json",
            "Authorization": "Bearer sk-or-test",
        })
        self.assertEqual(first.kwargs["timeout"], (5.0, 15.0))
        self.assertNotIn("Authorization", second.kwargs["headers"])

    @patch("localforge.core.cloud_engine.requests.get")
    def test_scan_falls_back_to_the_v1_model_list(self, get):
        # Perplexity serves chat at /chat/completions and the catalog at
        # /v1/models, so the first candidate 404s.
        get.side_effect = [
            FakeModelResponse(404, {}),
            FakeModelResponse(200, {"data": [{"id": "sonar-pro"}]}),
            FakeModelResponse(401, {}),
        ]

        report = CloudEngine.scan_models_detailed(
            "https://api.perplexity.example", "pplx-test"
        )

        self.assertEqual(report["models"], ["sonar-pro"])
        called = [call.args[0] for call in get.call_args_list]
        self.assertEqual(
            called[:2],
            [
                "https://api.perplexity.example/models",
                "https://api.perplexity.example/v1/models",
            ],
        )

    @patch("localforge.core.cloud_engine.requests.get")
    def test_scan_reports_a_provider_without_a_model_list(self, get):
        get.return_value = FakeModelResponse(404, {})

        with self.assertRaisesRegex(RuntimeError, "does not publish a model list"):
            CloudEngine.scan_models("https://api.perplexity.example", "pplx-test")

    @patch("localforge.core.cloud_engine.requests.get")
    def test_scan_flags_a_catalog_that_ignores_the_key(self, get):
        # The provider answers with or without the key: the scan proved the
        # URL works but never exercised the key.
        get.side_effect = [
            FakeModelResponse(200, {"data": [{"id": "model-a"}]}),
            FakeModelResponse(200, {"data": [{"id": "model-a"}]}),
        ]

        report = CloudEngine.scan_models_detailed(
            "https://openrouter.example/api/v1", "sk-or-test"
        )

        self.assertTrue(report["public_catalog"])
        self.assertFalse(report["key_verified"])

    @patch("localforge.core.cloud_engine.requests.get")
    def test_scan_marks_the_key_as_verified_on_a_protected_catalog(self, get):
        get.side_effect = [
            FakeModelResponse(200, {"data": [{"id": "model-a"}]}),
            FakeModelResponse(401, {}),
        ]

        report = CloudEngine.scan_models_detailed(
            "https://api.groq.example/openai/v1", "gsk-test"
        )

        self.assertFalse(report["public_catalog"])
        self.assertTrue(report["key_verified"])

    @patch("localforge.core.cloud_engine.requests.get")
    def test_scans_without_key_and_accepts_models_array(self, get):
        get.return_value = FakeModelResponse(200, {"models": [{"id": "model-x"}]})

        self.assertEqual(
            CloudEngine.scan_models("https://provider.example/v1", ""),
            ["model-x"],
        )
        self.assertNotIn("Authorization", get.call_args.kwargs["headers"])

    @patch("localforge.core.cloud_engine.requests.get")
    def test_scan_reports_authentication_failure_without_echoing_key(self, get):
        get.return_value = FakeModelResponse(401, {})

        with self.assertRaisesRegex(RuntimeError, "HTTP 401"):
            CloudEngine.scan_models("https://provider.example/v1", "sk-secret")

    def test_lists_every_cached_model_with_user_selected_capabilities(self):
        config = FakeConfig({
            "cloud_model": "model-a",
            "cloud_models": ["model-a", "model-b"],
            "cloud_model_metadata": {
                "model-a": {"thinking": True, "vision": False, "profile": "compact"},
            },
        })
        models = CloudEngine(config).list_models()

        self.assertEqual([model.id for model in models], ["model-a", "model-b"])
        self.assertIn("THINKING", models[0].name)
        self.assertIn("COMPACT", models[0].name)
        self.assertEqual(models[0].meta["thinking"], True)

    def test_selected_thinking_model_sends_reasoning_effort(self):
        response = FakeResponse([b"data: [DONE]"])
        config = FakeConfig({
            "cloud_base_url": "https://provider.example/v1",
            "cloud_api_key": "",
            "cloud_model": "reasoning-model",
            "cloud_model_metadata": {
                "reasoning-model": {"thinking": True},
            },
        })
        engine = CloudEngine(config)
        engine._session = FakeSession(response)
        engine.start("reasoning-model")

        list(engine.stream_chat(
            [{"role": "user", "content": "think this through"}],
            sampling={},
        ))

        _url, request = engine._session.request
        self.assertEqual(request["json"]["reasoning_effort"], "medium")

    def test_fast_route_keeps_cloud_reasoning_effort_low(self):
        response = FakeResponse([b"data: [DONE]"])
        config = FakeConfig({
            "cloud_base_url": "https://provider.example/v1",
            "cloud_api_key": "",
            "cloud_model": "reasoning-model",
            "cloud_model_metadata": {
                "reasoning-model": {"thinking": True},
            },
        })
        engine = CloudEngine(config)
        engine._session = FakeSession(response)
        engine.start("reasoning-model")

        list(engine.stream_chat(
            [{"role": "user", "content": "say hi"}],
            sampling={},
            extra={"_localforge_mode": "fast"},
        ))

        _url, request = engine._session.request
        self.assertEqual(request["json"]["reasoning_effort"], "low")


if __name__ == "__main__":
    unittest.main()
