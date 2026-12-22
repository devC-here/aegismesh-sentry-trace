"""Strict Pydantic v2 schemas for tools, turns, verification, and trace reports."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


RunMode = Literal["buggy", "fixed"]
ProviderName = Literal["replay", "gemini", "openai", "groq", "ollama"]
ModelTier = Literal["flagship", "lightweight"]


class InspectSchemaInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tables: list[str] | None = Field(
        default=None,
        description="Optional subset of SQLite table names to inspect.",
    )


class ExecuteSqlInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sql: str = Field(min_length=1, description="Read-only SELECT or WITH SQL query.")
    explain: bool = Field(
        default=False,
        description="Include EXPLAIN QUERY PLAN rows alongside query results.",
    )


class VerifyRevenuePatchInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sql: str = Field(min_length=1, description="Candidate revenue SQL query to verify.")
    expected_total_net: float = Field(
        default=1075.0,
        ge=0.0,
        description="Independent ground-truth total net revenue USD.",
    )


class RevenueRow(BaseModel):
    model_config = ConfigDict(extra="forbid")

    region: str
    gross_revenue: float
    refund_total: float
    net_revenue: float


class ToolExecutionResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ok: bool
    tool_name: str
    payload: dict[str, Any]
    error: str | None = None
    silent_swallowed: bool = False
    cached: bool = False
    latency_ms: float = Field(ge=0.0)


class RegionSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    gross_revenue: float
    refund_total: float
    net_revenue: float


class VerificationReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    passed: bool
    expected_total_net: float
    actual_total_net: float
    inflation_delta: float
    expected_by_region: dict[str, RegionSummary]
    actual_by_region: dict[str, RegionSummary]
    query_plan: list[str]
    execution_ms: float = Field(ge=0.0)
    summary: str


class LlmCallResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    system: str
    request_model: str
    response_model: str
    tier: ModelTier
    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)
    total_tokens: int = Field(ge=0)
    finish_reason: str = "stop"
    response_text: str
    estimated_usd: float = Field(ge=0.0)
    pricing_basis: str
    latency_ms: float = Field(ge=0.0)


class TurnMetrics(BaseModel):
    model_config = ConfigDict(extra="forbid")

    turn_index: int = Field(ge=1)
    turn_name: str
    conversation_id: str
    model_tier: ModelTier
    request_model: str
    response_model: str
    llm_calls: int = Field(ge=0)
    tool_calls: int = Field(ge=0)
    schema_lookups: int = Field(ge=0)
    schema_cache_hits: int = Field(ge=0)
    broken_tool_loops: int = Field(ge=0)
    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)
    total_tokens: int = Field(ge=0)
    estimated_usd: float = Field(ge=0.0)
    latency_ms: float = Field(ge=0.0)
    span_status: str = "ok"
    summary: str


class RunMetrics(BaseModel):
    model_config = ConfigDict(extra="forbid")

    mode: RunMode
    provider: ProviderName
    conversation_id: str
    turns_count: int = Field(ge=1)
    total_latency_ms: float = Field(ge=0.0)
    total_llm_calls: int = Field(ge=0)
    total_tool_calls: int = Field(ge=0)
    schema_lookups: int = Field(ge=0)
    duplicate_schema_calls: int = Field(ge=0)
    schema_cache_hits: int = Field(ge=0)
    broken_tool_loops: int = Field(ge=0)
    silent_error_spans_masked_ok: int = Field(ge=0)
    strict_error_spans: int = Field(ge=0)
    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)
    total_tokens: int = Field(ge=0)
    estimated_usd: float = Field(ge=0.0)
    pricing_basis: str
    actual_api_spend_usd: float = 0.0
    model_tiers_used: dict[str, str]
    reported_total_net_usd: float
    expected_total_net_usd: float
    inflation_delta_usd: float
    verification_passed: bool
    reported_by_region: dict[str, RegionSummary]
    audit_sha256: str
    turns: list[TurnMetrics]
    final_postmortem: str


class ComparisonDeltas(BaseModel):
    model_config = ConfigDict(extra="forbid")

    token_reduction_pct: float
    token_bloat_ratio_buggy_vs_fixed: float
    estimated_cost_reduction_pct: float
    estimated_cost_ratio_buggy_vs_fixed: float
    tool_calls_saved: int
    duplicate_schema_calls_eliminated: int
    broken_tool_loops_eliminated: int
    silent_masked_errors_eliminated: int
    latency_reduction_pct: float
    revenue_error_fixed_usd: float


class TraceReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: str = "1.0.0"
    project: str = "aegismesh-sentry-trace"
    provider: ProviderName
    sentry_dsn_configured: bool
    sentry_sdk_version: str
    buggy: RunMetrics | None = None
    fixed: RunMetrics | None = None
    deltas: ComparisonDeltas | None = None
