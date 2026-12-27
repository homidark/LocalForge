"""OpenAI-compatible cloud inference engine."""

from __future__ import annotations

import json
import time
from typing import Iterator
from urllib.parse import urlparse

import requests

from ..logbus import LogBus
from . import providers
from .engine_types import ModelEntry, ServerState


class CloudEngine:
    name = "cloud"

    def __init__(self, config, log: LogBus | None = None) -> None:
        self.config = config
        self.log = log or LogBus()
        self._session = requests.Session()
        self._state = ServerState()
        self._model = ""

    @property
    def state(self) -> ServerState:
        return self._state

    @property
    def running(self) -> bool:
        return self._state.running

    def _settings(self) -> tuple[str, str, str]:
        base_url = str(self.config.get("cloud_base_url") or "").strip().rstrip("/")
        api_key = str(self.config.get("cloud_api_key") or "").strip()
        model = str(self.config.get("cloud_model") or "").strip()
        if not base_url:
            # No URL was typed: the key format may name the provider.
            base_url = providers.base_url_for_key(api_key)
        if not base_url:
            # A provider picked in Settings still knows its own URL.
            preset = providers.provider_by_id(
                str(self.config.get("cloud_provider") or "")
            )
            if preset is not None:
                base_url = preset.base_url
        parsed = urlparse(base_url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            if api_key:
                raise RuntimeError(
                    "no API base URL is known for this API key format - pick a "
                    "provider in Settings or type the provider's API URL"
                )
            raise RuntimeError("configure a valid HTTP or HTTPS cloud API base URL in Settings")
        if not model:
            raise RuntimeError("configure a cloud model name in Settings")
        return base_url, api_key, model

    @staticmethod
    def _chat_url(base_url: str) -> str:
        if base_url.endswith("/chat/completions"):
            return base_url
        if base_url.endswith("/models"):
            base_url = base_url[: -len("/models")]
        return f"{base_url}/chat/completions"

    @staticmethod
    def _models_url(base_url: str) -> str:
        base_url = base_url.rstrip("/")
        if base_url.endswith("/models"):
            return base_url
        if base_url.endswith("/chat/completions"):
            base_url = base_url[: -len("/chat/completions")]
        return f"{base_url}/models"

    @staticmethod
    def _models_url_candidates(base_url: str) -> list[str]:
        """Every model-list URL worth trying for this base URL.

        Most providers publish their catalog at ``<base>/models``, but a few
        split the API: Perplexity, for example, serves chat at
        ``/chat/completions`` and the catalog under ``/v1/models``. The
        second candidate covers that case without a per-provider table.
        """
        base = base_url.rstrip("/")
        if base.endswith("/chat/completions"):
            base = base[: -len("/chat/completions")]
        if base.endswith("/models"):
            base = base[: -len("/models")]
        candidates = [f"{base}/models"]
        if base.endswith("/v1"):
            parent = base[: -len("/v1")]
            candidates.append(f"{parent}/v1/models")
        else:
            candidates.append(f"{base}/v1/models")
        unique: list[str] = []
        for url in candidates:
            if url not in unique:
                unique.append(url)
        return unique

    @staticmethod
    def scan_models_detailed(base_url: str, api_key: str = "") -> dict:
        """Load the model catalog and report whether the key was really used.

        Some providers publish their catalog to anyone - OpenRouter and
        NVIDIA NIM answer ``/models`` without any credential. For those, a
        successful scan proves the URL works but says nothing about the key,
        so the caller is told which of the two happened.
        """
        base_url = str(base_url or "").strip().rstrip("/")
        api_key = str(api_key or "").strip()
        if not base_url:
            # The key format may name the provider (sk-or- -> OpenRouter, ...).
            base_url = providers.base_url_for_key(api_key)
        parsed = urlparse(base_url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise RuntimeError("enter a valid HTTP or HTTPS API base URL")

        headers = {"Accept": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"

        response = None
        used_url = ""
        for url in CloudEngine._models_url_candidates(base_url):
            try:
                response = requests.get(
                    url,
                    headers=headers,
                    timeout=(5.0, 15.0),
                )
            except requests.RequestException as exc:
                raise RuntimeError(f"could not reach the model-list API: {exc}") from exc
            if response.status_code == 404:
                # This provider does not serve a catalog here; try the next.
                continue
            used_url = url
            break

        if response is None or not used_url:
            raise RuntimeError(
                "this provider does not publish a model list - type the model ID "
                "in the MODEL field yourself"
            )

        if not 200 <= response.status_code < 300:
            raise RuntimeError(f"model-list API returned HTTP {response.status_code}")
        try:
            payload = response.json()
        except ValueError as exc:
            raise RuntimeError("model-list API returned invalid JSON") from exc

        if not isinstance(payload, dict):
            raise RuntimeError("model-list API returned an unexpected response")
        entries = payload.get("data", payload.get("models"))
        if not isinstance(entries, list):
            raise RuntimeError("model-list response has no models list")

        model_ids: list[str] = []
        seen: set[str] = set()
        for entry in entries:
            model_id = entry if isinstance(entry, str) else (
                entry.get("id") if isinstance(entry, dict) else None
            )
            if isinstance(model_id, str) and model_id.strip():
                model_id = model_id.strip()
                if model_id not in seen:
                    model_ids.append(model_id)
                    seen.add(model_id)
        if not model_ids:
            raise RuntimeError("model-list response contained no model IDs")

        # Was the key actually checked? Ask the same URL without it.
        key_verified: bool | None = None
        if api_key:
            try:
                anonymous = requests.get(
                    used_url,
                    headers={"Accept": "application/json"},
                    timeout=(5.0, 15.0),
                )
                key_verified = not (200 <= anonymous.status_code < 300)
            except requests.RequestException:
                key_verified = None

        return {
            "models": model_ids,
            "models_url": used_url,
            # None means "could not tell"; False means the catalog is public
            # and the key was never exercised by the scan.
            "key_verified": key_verified,
            "public_catalog": key_verified is False,
        }

    @staticmethod
    def scan_models(base_url: str, api_key: str = "") -> list[str]:
        """Validate credentials and return every model ID exposed by /models."""
        return CloudEngine.scan_models_detailed(base_url, api_key)["models"]

    @staticmethod
    def test_chat(
        base_url: str,
        api_key: str = "",
        model: str = "",
        *,
        prompt: str = "Reply with the single word OK.",
    ) -> dict:
        """Send one tiny real prompt so a model can be checked end to end.

        The model-list check proves the URL and key work; this proves the
        selected model actually answers. Returns the reply, the wall-clock
        latency and the provider's usage block.
        """
        base_url = str(base_url or "").strip().rstrip("/")
        api_key = str(api_key or "").strip()
        if not base_url:
            base_url = providers.base_url_for_key(api_key)
        parsed = urlparse(base_url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise RuntimeError("enter a valid HTTP or HTTPS API base URL")
        model = str(model or "").strip()
        if not model:
            raise RuntimeError("enter the model ID to test")

        headers = {"Accept": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        payload = {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "stream": False,
            "max_tokens": 24,
            "temperature": 0,
        }

        started = time.perf_counter()
        try:
            response = requests.post(
                CloudEngine._chat_url(base_url),
                json=payload,
                headers=headers,
                timeout=(10.0, 120.0),
            )
        except requests.RequestException as exc:
            raise RuntimeError(f"could not reach the chat API: {exc}") from exc
        elapsed = time.perf_counter() - started

        if not 200 <= response.status_code < 300:
            raise RuntimeError(
                f"chat API returned HTTP {response.status_code}: {response.text[:400]}"
            )

        reply = ""
        finish = ""
        usage: dict = {}
        content_type = str(response.headers.get("Content-Type") or "").lower()
        if "text/event-stream" in content_type:
            # Some providers stream even when stream=false was requested.
            pieces: list[str] = []
            for raw in response.text.splitlines():
                raw = raw.strip()
                if not raw.startswith("data:"):
                    continue
                data = raw[5:].strip()
                if data == "[DONE]":
                    break
                try:
                    obj = json.loads(data)
                except ValueError:
                    continue
                if obj.get("error"):
                    raise RuntimeError(f"chat API error: {obj['error']}")
                if obj.get("usage"):
                    usage = obj["usage"]
                for choice in obj.get("choices") or []:
                    parts = (choice.get("delta") or {}).get("content")
                    if isinstance(parts, str):
                        pieces.append(parts)
                    finish = choice.get("finish_reason") or finish
            reply = "".join(pieces)
        else:
            try:
                obj = response.json()
            except ValueError as exc:
                raise RuntimeError("chat API returned invalid JSON") from exc
            if not isinstance(obj, dict):
                raise RuntimeError("chat API returned an unexpected response")
            if obj.get("error"):
                raise RuntimeError(f"chat API error: {obj['error']}")
            choices = obj.get("choices") or []
            if not choices or not isinstance(choices[0], dict):
                raise RuntimeError("chat API response has no choices")
            message = choices[0].get("message") or {}
            raw_reply = message.get("content")
            if isinstance(raw_reply, list):
                reply = "".join(
                    str(part.get("text", "")) if isinstance(part, dict) else str(part)
                    for part in raw_reply
                )
            elif isinstance(raw_reply, str):
                reply = raw_reply
            finish = str(choices[0].get("finish_reason") or "")
            usage = obj.get("usage") or {}

        return {
            "model": model,
            "reply": reply.strip(),
            "elapsed": elapsed,
            "usage": usage if isinstance(usage, dict) else {},
            "finish_reason": finish,
        }

    def list_models(self) -> list[ModelEntry]:
        model = str(self.config.get("cloud_model") or "").strip()
        configured_models = self.config.get("cloud_models")
        if isinstance(configured_models, list):
            model_ids = [
                item.strip() for item in configured_models
                if isinstance(item, str) and item.strip()
            ]
        else:
            model_ids = [model] if model else []
        metadata = self.config.get("cloud_model_metadata") or {}
        if not isinstance(metadata, dict):
            metadata = {}

        entries = []
        for model_id in model_ids:
            model_meta = metadata.get(model_id, {})
            if not isinstance(model_meta, dict):
                model_meta = {}
            tags = []
            if model_meta.get("thinking"):
                tags.append("THINKING")
            if model_meta.get("vision"):
                tags.append("VISION")
            profile = model_meta.get("profile")
            if profile in ("compact", "normal"):
                tags.append(profile.upper())
            name = f"{model_id}  [{' · '.join(tags)}]" if tags else model_id
            entries.append(ModelEntry(
                id=model_id,
                name=name,
                source="cloud",
                meta=dict(model_meta),
            ))
        return entries

    def start(self, model: str, *, ctx: int = 4096, **kwargs) -> None:
        base_url, _api_key, configured_model = self._settings()
        selected = (model or configured_model).strip()
        if not selected:
            raise RuntimeError("configure a cloud model name in Settings")
        self._model = selected
        self._state = ServerState(
            running=True,
            model_path=selected,
            backend="cloud",
            started_at=time.time(),
            warm=True,
        )
        self.log.info("cloud", f"ready to send requests to {base_url} using {selected}")

    def stop(self) -> None:
        self._state = ServerState()
        self._model = ""

    def warmup(self, **kwargs) -> float:
        return 0.0

    def delete_model(self, model_id: str) -> bool:
        return False

    def stream_chat(
        self,
        messages: list[dict],
        *,
        sampling: dict,
        tools: list[dict] | None = None,
        extra: dict | None = None,
        timeout: float = 300.0,
    ) -> Iterator[dict]:
        if not self.running or not self._model:
            raise RuntimeError("no cloud model is selected")
        base_url, api_key, _configured_model = self._settings()
        headers = {"Accept": "text/event-stream"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        payload: dict = {
            "model": self._model,
            "messages": messages,
            "stream": True,
            "temperature": sampling.get("temperature", 0.7),
            "top_p": sampling.get("top_p", 0.9),
            "max_tokens": int(sampling.get("max_tokens", 1024)),
        }
        extra = extra or {}
        route_mode = str(extra.get("_localforge_mode") or "think").lower()
        model_metadata = self.config.get("cloud_model_metadata") or {}
        if isinstance(model_metadata, dict):
            selected_metadata = model_metadata.get(self._model) or {}
            if isinstance(selected_metadata, dict) and selected_metadata.get("thinking"):
                # Only THINK mode spends full reasoning effort; direct/fast
                # routes keep it minimal so answers arrive promptly.
                payload["reasoning_effort"] = (
                    "medium" if route_mode == "think" else "low"
                )
        if sampling.get("seed") is not None:
            payload["seed"] = sampling["seed"]
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"

        tool_calls: dict[int, dict] = {}
        usage: dict = {}
        finish = "stop"
        try:
            with self._session.post(
                self._chat_url(base_url),
                json=payload,
                headers=headers,
                stream=True,
                timeout=(10.0, timeout),
            ) as resp:
                if resp.status_code != 200:
                    raise RuntimeError(
                        f"cloud API returned HTTP {resp.status_code}: {resp.text[:400]}"
                    )
                for raw in resp.iter_lines(decode_unicode=True):
                    if not raw:
                        continue
                    if isinstance(raw, bytes):
                        raw = raw.decode("utf-8", errors="replace")
                    if not raw.startswith("data:"):
                        continue
                    data = raw[5:].strip()
                    if data == "[DONE]":
                        break
                    try:
                        obj = json.loads(data)
                    except ValueError:
                        continue
                    if obj.get("error"):
                        raise RuntimeError(f"cloud API error: {obj['error']}")
                    if obj.get("usage"):
                        usage = obj["usage"]
                    for choice in obj.get("choices") or []:
                        delta = choice.get("delta") or {}
                        text = delta.get("content")
                        if isinstance(text, str) and text:
                            yield {"type": "delta", "text": text}
                        reasoning = delta.get("reasoning_content") or delta.get("reasoning")
                        if isinstance(reasoning, str) and reasoning:
                            yield {"type": "thinking", "text": reasoning}
                        for item in delta.get("tool_calls") or []:
                            index = int(item.get("index", 0))
                            slot = tool_calls.setdefault(
                                index, {"id": "", "name": "", "arguments": ""}
                            )
                            if item.get("id"):
                                slot["id"] = item["id"]
                            function = item.get("function") or {}
                            if function.get("name"):
                                slot["name"] += function["name"]
                            if function.get("arguments"):
                                slot["arguments"] += function["arguments"]
                        reason = choice.get("finish_reason")
                        if reason:
                            finish = str(reason)
        except requests.RequestException as exc:
            raise RuntimeError(f"could not reach the cloud API: {exc}") from exc

        calls = [
            {
                "id": item["id"],
                "name": item["name"],
                "arguments": item["arguments"],
            }
            for _index, item in sorted(tool_calls.items())
            if item["name"]
        ]
        yield {
            "type": "end",
            "finish_reason": finish,
            "tool_calls": calls,
            "usage": usage,
        }
