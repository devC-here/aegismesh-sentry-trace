"""Documented published-tier pricing constants for estimated USD cost attribution.

NOTE: Replay mode makes zero paid API calls (actual_api_spend_usd = 0.0).
All `estimated_usd` values use transparent published-tier USD / 1M token
rates so Sentry waterfalls can quantify model-tier routing and token bloat.
"""

from __future__ import annotations

from dataclasses import dataclass

from .models import ModelTier, ProviderName


PRICING_BASIS = "published_tier_estimate_usd_per_1m_tokens_not_actual_spend"


@dataclass(frozen=True)
class ModelRate:
    input_usd_per_1m: float
    output_usd_per_1m: float
    tier_label: str


# Representative published-tier rates (USD per 1M input / output tokens).
MODEL_RATES: dict[str, ModelRate] = {
    # Replay benchmark tiers modeled after standard flagship vs lightweight API pricing.
    "gpt-4o": ModelRate(2.50, 10.00, "flagship"),
    "gpt-4o-mini": ModelRate(0.15, 0.60, "lightweight"),
    # Google Gemini published tier rates.
    "gemini-2.5-pro": ModelRate(1.25, 10.00, "flagship"),
    "gemini-2.5-flash": ModelRate(0.30, 2.50, "lightweight"),
    # Groq published tier rates.
    "llama-3.3-70b-versatile": ModelRate(0.59, 0.79, "flagship"),
    "llama-3.1-8b-instant": ModelRate(0.05, 0.08, "lightweight"),
    # Local Ollama inference (zero per-token API charge).
    "qwen2.5-coder:7b": ModelRate(0.0, 0.0, "flagship-local"),
    "llama3.2:1b": ModelRate(0.0, 0.0, "lightweight-local"),
}

FALLBACK_RATES: dict[ModelTier, ModelRate] = {
    "flagship": ModelRate(2.50, 10.00, "flagship-fallback"),
    "lightweight": ModelRate(0.15, 0.60, "lightweight-fallback"),
}

REPLAY_MODELS: dict[ModelTier, str] = {
    "flagship": "gpt-4o",
    "lightweight": "gpt-4o-mini",
}


def estimate_usd(
    model: str,
    input_tokens: int,
    output_tokens: int,
    tier: ModelTier = "flagship",
    provider: ProviderName = "replay",
) -> float:
    """Return deterministic estimated USD cost rounded to 6 decimal places."""
    if provider == "ollama":
        return 0.0
    rate = MODEL_RATES.get(model) or FALLBACK_RATES[tier]
    cost = (input_tokens * rate.input_usd_per_1m + output_tokens * rate.output_usd_per_1m) / 1_000_000.0
    return round(cost, 6)


def estimate_tokens(text: str) -> int:
    """Deterministic lightweight token approximation (~4 chars/token) for replay mode."""
    if not text:
        return 0
    return max(1, (len(text) + 3) // 4)
