"""Hugging Face Hub REST client (search, model cards, GGUF file listing)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Iterable

import requests

from ..logbus import LogBus

HF_API = "https://huggingface.co/api"
HF_WEB = "https://huggingface.co"

QUANT_RE = re.compile(
    r"(IQ[1-4]_[A-Z0-9_]+|Q[2-8]_K_[SML]|Q[2-8]_K|Q[2-8]_[0-9]|F16|BF16|F32|FP16|FP32)",
    re.IGNORECASE,
)
PARAM_RE = re.compile(r"(\d+(?:\.\d+)?)\s*[xX]\s*(\d+(?:\.\d+)?)\s*[bB]\b|(\d+(?:\.\d+)?)\s*[bB]\b")


class HFError(RuntimeError):
    pass


@dataclass
class ModelFile:
    name: str
    size: int = 0
    quant: str = ""
    is_gguf: bool = False

    @property
    def size_gb(self) -> float:
        return self.size / (1024 ** 3)

    @property
    def basename(self) -> str:
        return self.name.rsplit("/", 1)[-1]

    @property
    def mmproj(self) -> bool:
        return "mmproj" in self.name.lower()


@dataclass
class HFModel:
    id: str
    downloads: int = 0
    likes: int = 0
    pipeline_tag: str = ""
    tags: list[str] = field(default_factory=list)
    last_modified: str = ""
    gated: bool = False
    params_b: float | None = None
    license: str = ""
    files: list[ModelFile] = field(default_factory=list)

    @property
    def author(self) -> str:
        return self.id.split("/", 1)[0] if "/" in self.id else ""

    @property
    def short_name(self) -> str:
        return self.id.split("/", 1)[-1]

    @property
    def gguf_files(self) -> list[ModelFile]:
        return [f for f in self.files if f.is_gguf and not f.mmproj]


def parse_params(text: str) -> float | None:
    """Best-effort parameter count in billions from a repo/file name."""
    best: float | None = None
    for m in PARAM_RE.finditer(text or ""):
        if m.group(1) and m.group(2):
            try:
                total = float(m.group(1)) * float(m.group(2))
            except ValueError:
                continue
        elif m.group(3):
            try:
                total = float(m.group(3))
            except ValueError:
                continue
        else:
            continue
        if total <= 0 or total > 5000:
            continue
        best = total if best is None else max(best, total)
    return best


def parse_quant(name: str) -> str:
    base = name.rsplit("/", 1)[-1]
    matches = QUANT_RE.findall(base)
    if not matches:
        return ""
    return matches[-1].upper()


class HFClient:
    def __init__(self, token: str = "", log: LogBus | None = None) -> None:
        self.token = token.strip()
        self.log = log or LogBus()
        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": "LocalForge/1.0 (+desktop)",
            "Accept": "application/json",
        })

    # ------------------------------------------------------------------ util
    def set_token(self, token: str) -> None:
        self.token = (token or "").strip()

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"} if self.token else {}

    def _get(self, url: str, params: dict[str, Any] | None = None,
             timeout: float = 25.0) -> Any:
        try:
            resp = self.session.get(
                url, params=params, headers=self._headers(), timeout=timeout
            )
        except requests.RequestException as exc:
            raise HFError(f"network error: {exc}") from exc
        if resp.status_code == 401:
            raise HFError("401 unauthorized - this model is gated; add a HF token in Settings")
        if resp.status_code == 404:
            raise HFError("404 not found")
        if resp.status_code != 200:
            raise HFError(f"HTTP {resp.status_code}: {resp.text[:160]}")
        try:
            return resp.json()
        except ValueError as exc:
            raise HFError("invalid JSON from hub") from exc

    # ---------------------------------------------------------------- search
    def search(
        self,
        query: str = "",
        *,
        library: str = "gguf",
        task: str = "text-generation",
        sort: str = "downloads",
        limit: int = 40,
        cursor: str | None = None,
    ) -> tuple[list[HFModel], str | None]:
        params: dict[str, Any] = {
            "limit": limit,
            "sort": sort,
            "direction": -1,
            "full": "true",
            "config": "true",
        }
        if query.strip():
            params["search"] = query.strip()
        filters: list[str] = []
        if library:
            filters.append(library)
        if task:
            filters.append(task)
        if filters:
            params["filter"] = filters
        if cursor:
            params["cursor"] = cursor

        data = self._get(f"{HF_API}/models", params)
        if not isinstance(data, list):
            raise HFError("unexpected search payload")
        models = [self._to_model(item) for item in data]
        next_cursor = None
        if models and len(models) >= limit:
            link = models[-1].id
            next_cursor = link
        return models, next_cursor

    def _to_model(self, item: dict[str, Any]) -> HFModel:
        repo_id = item.get("modelId") or item.get("id") or ""
        card = item.get("cardData") or {}
        lic = ""
        if isinstance(card, dict):
            raw_lic = card.get("license")
            if isinstance(raw_lic, list):
                lic = ", ".join(str(x) for x in raw_lic)
            elif raw_lic:
                lic = str(raw_lic)
        tags = list(item.get("tags") or [])
        return HFModel(
            id=repo_id,
            downloads=int(item.get("downloads") or 0),
            likes=int(item.get("likes") or 0),
            pipeline_tag=str(item.get("pipeline_tag") or ""),
            tags=tags,
            last_modified=str(item.get("lastModified") or ""),
            gated=bool(item.get("gated")),
            params_b=parse_params(repo_id),
            license=lic,
        )

    # ------------------------------------------------------------- details
    def model_info(self, repo_id: str) -> HFModel:
        data = self._get(f"{HF_API}/models/{repo_id}", {"blobs": "true", "config": "true"})
        if not isinstance(data, dict):
            raise HFError("unexpected model payload")
        model = self._to_model(data)
        siblings = data.get("siblings") or []
        files: list[ModelFile] = []
        for sib in siblings:
            if not isinstance(sib, dict):
                continue
            name = str(sib.get("rfilename") or "")
            if not name:
                continue
            size = int(sib.get("size") or 0)
            is_gguf = name.lower().endswith(".gguf")
            files.append(ModelFile(
                name=name,
                size=size,
                quant=parse_quant(name) if is_gguf else "",
                is_gguf=is_gguf,
            ))
        model.files = files
        if model.params_b is None:
            model.params_b = parse_params(" ".join(f.name for f in files))
        return model

    def download_url(self, repo_id: str, filename: str) -> str:
        return f"{HF_WEB}/{repo_id}/resolve/main/{filename}"

    def split_files(self, repo_id: str, file: ModelFile) -> list[ModelFile]:
        """Resolve every shard in a split GGUF set, including file 00002..000NN."""
        match = re.search(r"-000(\d+)-of-(\d+)\.gguf$", file.name, re.IGNORECASE)
        if not match:
            return [file]
        prefix = file.name[:match.start()] + "-"
        count = int(match.group(2))
        info = self.model_info(repo_id)
        shard_names: dict[int, ModelFile] = {}
        for candidate in info.gguf_files:
            shard_match = re.match(
                rf"^{re.escape(prefix)}(\d{{5}})-of-(\d{{5}})\.gguf$",
                candidate.name,
                re.IGNORECASE,
            )
            if not shard_match:
                continue
            total = int(shard_match.group(2))
            if total == count:
                try:
                    index = int(re.search(r"-0*(\d+)-of-", candidate.name).group(1))
                except (AttributeError, ValueError):
                    continue
                shard_names[index] = candidate
        missing = [
            f"{prefix}{index:05d}-of-{count:05d}.gguf"
            for index in range(1, count + 1)
            if index not in shard_names
        ]
        if missing:
            names = ", ".join(missing)
            raise HFError(
                f"incomplete split GGUF in {repo_id}: Hugging Face is missing "
                f"shard(s): {names}. Choose another quantization or repository."
            )
        return [shard_names[index] for index in range(1, count + 1)]

    def auth_headers(self) -> dict[str, str]:
        return self._headers()


def merge_files(models: Iterable[HFModel]) -> list[ModelFile]:
    out: list[ModelFile] = []
    for m in models:
        out.extend(m.files)
    return out
