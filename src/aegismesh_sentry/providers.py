"""Deterministic replay provider and zero-bloat stdlib REST LLM providers.

Supported providers:
- `replay`: zero-API-key deterministic execution (actual_api_spend_usd = 0.0).
- `gemini`: Google Generative Language REST API (`GEMINI_API_KEY`).
- `openai`: OpenAI Chat Completions REST API (`OPENAI_API_KEY`).
- `groq`: Groq OpenAI-compatible REST API (`GROQ_API_KEY`).
- `ollama`: Local Ollama `/api/chat` REST endpoint (`OLLAMA_HOST`).
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from typing import Protocol

from .models import LlmCallResult, ModelTier, ProviderName
from .pricing import PRICING_BASIS, REPLAY_MODELS, estimate_tokens, estimate_usd


class LlmProvider(Protocol):
    name: ProviderName

    def resolve_model(self, tier: ModelTier) -> str:
        ...

    def chat(
        self,
        *,
        messages: list[dict[str, str]],
        tier: ModelTier,
        replay_response: str,
    ) -> LlmCallResult:
        ...


def _flatten_messages(messages: list[dict[str, str]]) -> str:
    return "\n".join(f"[{m.get('role', 'user')}] {m.get('content', '')}" for m in messages)


def _post_json(url: str, payload: dict, headers: dict[str, str], timeout: float = 45.0) -> dict:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json", **headers},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")[:500]
        raise RuntimeError(f"HTTP {exc.code} calling {url}: {body}") from exc


class ReplayProvider:
    """Deterministic local provider returning scripted realistic SRE responses."""

    name: ProviderName = "replay"

    def resolve_model(self, tier: ModelTier) -> str:
        return REPLAY_MODELS[tier]

    def chat(
        self,
        *,
        messages: list[dict[str, str]],
        tier: ModelTier,
        replay_response: str,
    ) -> LlmCallResult:
        t0 = time.perf_counter()
        model = self.resolve_model(tier)
        prompt_text = _flatten_messages(messages)
        input_tokens = estimate_tokens(prompt_text)
        output_tokens = estimate_tokens(replay_response)
        total_tokens = input_tokens + output_tokens
        cost = estimate_usd(
            model=model,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            tier=tier,
            provider=self.name,
        )
        # Keep replay fast and deterministic while measuring real elapsed time.
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 3)
        return LlmCallResult(
            system=self.name,
            request_model=model,
            response_model=model,
            tier=tier,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            total_tokens=total_tokens,
            finish_reason="stop",
            response_text=replay_response,
            estimated_usd=cost,
            pricing_basis=PRICING_BASIS,
            latency_ms=latency_ms,
        )


class OpenAICompatibleProvider:
    """Stdlib REST provider for OpenAI and Groq chat completions."""

    def __init__(
        self,
        *,
        name: ProviderName,
        base_url: str,
        api_key: str,
        flagship_model: str,
        lightweight_model: str,
    ) -> None:
        self.name = name
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key
        self._models: dict[ModelTier, str] = {
            "flagship": flagship_model,
            "lightweight": lightweight_model,
        }

    def resolve_model(self, tier: ModelTier) -> str:
        return self._models[tier]

    def chat(
        self,
        *,
        messages: list[dict[str, str]],
        tier: ModelTier,
        replay_response: str,  # unused for live calls
    ) -> LlmCallResult:
        del replay_response
        model = self.resolve_model(tier)
        t0 = time.perf_counter()
        raw = _post_json(
            f"{self._base_url}/chat/completions",
            {"model": model, "messages": messages, "temperature": 0.0},
            headers={"Authorization": f"Bearer {self._api_key}"},
        )
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 3)
        choice = (raw.get("choices") or [{}])[0]
        text = str((choice.get("message") or {}).get("content") or "")
        finish_reason = str(choice.get("finish_reason") or "stop")
        usage = raw.get("usage") or {}
        in_tok = int(usage.get("prompt_tokens") or estimate_tokens(_flatten_messages(messages)))
        out_tok = int(usage.get("completion_tokens") or estimate_tokens(text))
        total_tok = int(usage.get("total_tokens") or (in_tok + out_tok))
        resp_model = str(raw.get("model") or model)
        return LlmCallResult(
            system=self.name,
            request_model=model,
            response_model=resp_model,
            tier=tier,
            input_tokens=in_tok,
            output_tokens=out_tok,
            total_tokens=total_tok,
            finish_reason=finish_reason,
            response_text=text,
            estimated_usd=estimate_usd(resp_model, in_tok, out_tok, tier=tier, provider=self.name),
            pricing_basis=PRICING_BASIS,
            latency_ms=latency_ms,
        )


class GeminiProvider:
    """Stdlib REST provider for Google Gemini generateContent."""

    name: ProviderName = "gemini"

    def __init__(self, *, api_key: str, flagship_model: str, lightweight_model: str) -> None:
        self._api_key = api_key
        self._models: dict[ModelTier, str] = {
            "flagship": flagship_model,
            "lightweight": lightweight_model,
        }

    def resolve_model(self, tier: ModelTier) -> str:
        return self._models[tier]

    def chat(
        self,
        *,
        messages: list[dict[str, str]],
        tier: ModelTier,
        replay_response: str,
    ) -> LlmCallResult:
        del replay_response
        model = self.resolve_model(tier)
        system_parts = [m["content"] for m in messages if m.get("role") == "system"]
        contents = [
            {
                "role": "model" if m.get("role") == "assistant" else "user",
                "parts": [{"text": m.get("content", "")}],
            }
            for m in messages
            if m.get("role") != "system"
        ]
        body: dict = {
            "contents": contents,
            "generationConfig": {"temperature": 0.0},
        }
        if system_parts:
            body["systemInstruction"] = {"parts": [{"text": "\n".join(system_parts)}]}
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/{model}"
            f":generateContent?key={self._api_key}"
        )
        t0 = time.perf_counter()
        raw = _post_json(url, body, headers={})
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 3)
        cand = (raw.get("candidates") or [{}])[0]
        parts = ((cand.get("content") or {}).get("parts")) or []
        text = "".join(str(p.get("text", "")) for p in parts)
        finish_reason = str(cand.get("finishReason") or "stop").lower()
        usage = raw.get("usageMetadata") or {}
        in_tok = int(usage.get("promptTokenCount") or estimate_tokens(_flatten_messages(messages)))
        out_tok = int(usage.get("candidatesTokenCount") or estimate_tokens(text))
        total_tok = int(usage.get("totalTokenCount") or (in_tok + out_tok))
        resp_model = str(raw.get("modelVersion") or model)
        return LlmCallResult(
            system=self.name,
            request_model=model,
            response_model=resp_model,
            tier=tier,
            input_tokens=in_tok,
            output_tokens=out_tok,
            total_tokens=total_tok,
            finish_reason=finish_reason,
            response_text=text,
            estimated_usd=estimate_usd(resp_model, in_tok, out_tok, tier=tier, provider=self.name),
            pricing_basis=PRICING_BASIS,
            latency_ms=latency_ms,
        )


class OllamaProvider:
    """Stdlib REST provider for local Ollama `/api/chat`."""

    name: ProviderName = "ollama"

    def __init__(self, *, host: str, flagship_model: str, lightweight_model: str) -> None:
        self._host = host.rstrip("/")
        self._models: dict[ModelTier, str] = {
            "flagship": flagship_model,
            "lightweight": lightweight_model,
        }

    def resolve_model(self, tier: ModelTier) -> str:
        return self._models[tier]

    def chat(
        self,
        *,
        messages: list[dict[str, str]],
        tier: ModelTier,
        replay_response: str,
    ) -> LlmCallResult:
        del replay_response
        model = self.resolve_model(tier)
        t0 = time.perf_counter()
        raw = _post_json(
            f"{self._host}/api/chat",
            {"model": model, "messages": messages, "stream": False},
            headers={},
            timeout=120.0,
        )
        latency_ms = round((time.perf_counter() - t0) * 1000.0, 3)
        text = str((raw.get("message") or {}).get("content") or "")
        in_tok = int(raw.get("prompt_eval_count") or estimate_tokens(_flatten_messages(messages)))
        out_tok = int(raw.get("eval_count") or estimate_tokens(text))
        return LlmCallResult(
            system=self.name,
            request_model=model,
            response_model=str(raw.get("model") or model),
            tier=tier,
            input_tokens=in_tok,
            output_tokens=out_tok,
            total_tokens=in_tok + out_tok,
            finish_reason="stop",
            response_text=text,
            estimated_usd=0.0,
            pricing_basis="local_ollama_zero_api_cost",
            latency_ms=latency_ms,
        )


def create_provider(name: ProviderName) -> LlmProvider:
    """Construct the requested provider from environment variables."""
    if name == "replay":
        return ReplayProvider()

    if name == "gemini":
        key = os.getenv("GEMINI_API_KEY", "").strip()
        if not key:
            raise ValueError("GEMINI_API_KEY must be set when using --provider gemini.")
        return GeminiProvider(
            api_key=key,
            flagship_model=os.getenv("GEMINI_FLAGSHIP_MODEL", "gemini-2.5-pro"),
            lightweight_model=os.getenv("GEMINI_LIGHTWEIGHT_MODEL", "gemini-2.5-flash"),
        )

    if name == "openai":
        key = os.getenv("OPENAI_API_KEY", "").strip()
        if not key:
            raise ValueError("OPENAI_API_KEY must be set when using --provider openai.")
        return OpenAICompatibleProvider(
            name="openai",
            base_url="https://api.openai.com/v1",
            api_key=key,
            flagship_model=os.getenv("OPENAI_FLAGSHIP_MODEL", "gpt-4o"),
            lightweight_model=os.getenv("OPENAI_LIGHTWEIGHT_MODEL", "gpt-4o-mini"),
        )

    if name == "groq":
        key = os.getenv("GROQ_API_KEY", "").strip()
        if not key:
            raise ValueError("GROQ_API_KEY must be set when using --provider groq.")
        return OpenAICompatibleProvider(
            name="groq",
            base_url="https://api.groq.com/openai/v1",
            api_key=key,
            flagship_model=os.getenv("GROQ_FLAGSHIP_MODEL", "llama-3.3-70b-versatile"),
            lightweight_model=os.getenv("GROQ_LIGHTWEIGHT_MODEL", "llama-3.1-8b-instant"),
        )

    if name == "ollama":
        return OllamaProvider(
            host=os.getenv("OLLAMA_HOST", "http://localhost:11434"),
            flagship_model=os.getenv("OLLAMA_FLAGSHIP_MODEL", "qwen2.5-coder:7b"),
            lightweight_model=os.getenv("OLLAMA_LIGHTWEIGHT_MODEL", "llama3.2:1b"),
        )

    raise ValueError(f"Unsupported provider: {name}")
