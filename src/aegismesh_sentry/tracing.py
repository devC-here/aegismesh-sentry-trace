"""Verified sentry-sdk 3.1.0 OpenTelemetry AI Agent Monitoring helpers.

Key v3.1.0 API facts verified directly via introspection:
- Root/child spans use `sentry_sdk.start_span(name=..., attributes=...)`
  (`start_transaction` and `op=` kwarg were removed in v3).
- Operation types use `"sentry.op": OP.GEN_AI_*` plus `"gen_ai.operation.name"`.
- Conversation stitching uses `scope.set_conversation_id(id)` /
  `scope.remove_conversation_id()` (and `sentry_sdk.ai.utils.set_conversation_id`).
- GenAI payload capture uses `data_collection={"gen_ai": {"inputs": ..., "outputs": ...}}`
  (`send_default_pii` was removed in v3).
- `Span.status` only accepts `"ok"` or `"error"`; OTel detail `"internal_error"`
  is recorded alongside via `"sentry.status_detail"` and `"otel.status_code"`.
"""

from __future__ import annotations

import json
import os
from contextlib import contextmanager
from typing import Any, Iterator

import sentry_sdk
from sentry_sdk.ai.utils import set_conversation_id as _ai_set_conversation_id
from sentry_sdk.consts import OP, SPANDATA
from sentry_sdk.transport import Transport

from .models import LlmCallResult, ModelTier


AGENT_NAME = "aegismesh-sql-fanout-debugger"
SPAN_OP_KEY = "sentry.op"
TOOL_TYPE_KEY = "gen_ai.tool.type"


def get_sdk_version() -> str:
    return str(getattr(sentry_sdk, "VERSION", "unknown"))


def _parse_bool(raw: str | None, default: bool = True) -> bool:
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def init_sentry(
    dsn: str | None = None,
    transport: Transport | None = None,
    environment: str | None = None,
    release: str | None = None,
    traces_sample_rate: float | None = None,
    capture_llm_io: bool | None = None,
) -> bool:
    """Initialize Sentry SDK 3.1.0 when a DSN or custom transport is provided.

    Returns True if Sentry tracing is active, False if running offline without DSN.
    """
    resolved_dsn = (dsn if dsn is not None else os.getenv("SENTRY_DSN", "")).strip()
    if not resolved_dsn and transport is None:
        return False

    env = environment or os.getenv("SENTRY_ENVIRONMENT", "development")
    rel = release or os.getenv("SENTRY_RELEASE", "aegismesh-sentry-trace@0.1.0")
    rate_raw = os.getenv("SENTRY_TRACES_SAMPLE_RATE", "1.0")
    rate = traces_sample_rate if traces_sample_rate is not None else float(rate_raw)
    io_enabled = (
        capture_llm_io
        if capture_llm_io is not None
        else _parse_bool(os.getenv("SENTRY_SEND_DEFAULT_PII"), default=True)
    )

    kwargs: dict[str, Any] = {
        "dsn": resolved_dsn or "https://public@example.invalid/1",
        "environment": env,
        "release": rel,
        "traces_sample_rate": rate,
        "auto_session_tracking": False,
        "data_collection": {
            "gen_ai": {"inputs": io_enabled, "outputs": io_enabled},
        },
    }
    if transport is not None:
        kwargs["transport"] = transport

    sentry_sdk.init(**kwargs)
    return True


def flush_sentry(timeout: float = 5.0) -> None:
    """Flush buffered v3 span envelopes if a Sentry client is initialized."""
    if sentry_sdk.is_initialized():
        sentry_sdk.flush(timeout=timeout)


def _safe_json(value: Any, max_chars: int = 12_000) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, sort_keys=True)
    if len(text) > max_chars:
        return text[: max_chars - 3] + "..."
    return text


def set_span_ok(span: Any) -> None:
    span.status = "ok"
    span.set_attribute("otel.status_code", "OK")


def set_span_error(span: Any, error_type: str, message: str) -> None:
    """Record explicit failure status using valid sentry-sdk 3.1.0 Span.status."""
    span.status = "error"
    span.set_attribute("otel.status_code", "ERROR")
    span.set_attribute("sentry.status_detail", "internal_error")
    span.set_attribute("error.type", error_type)
    span.set_attribute("error.message", message[:500])


@contextmanager
def conversation_scope(conversation_id: str) -> Iterator[None]:
    """Attach `gen_ai.conversation.id` across turns and always clean it up."""
    scope = sentry_sdk.get_current_scope()
    _ai_set_conversation_id(conversation_id)
    try:
        yield
    finally:
        scope.remove_conversation_id()


@contextmanager
def invoke_agent_span(
    *,
    mode: str,
    turn_name: str,
    turn_index: int,
    provider: str,
    request_model: str,
    model_tier: ModelTier,
    conversation_id: str,
) -> Iterator[Any]:
    """Create a root `gen_ai.invoke_agent` segment span for one conversation turn."""
    attrs: dict[str, Any] = {
        SPAN_OP_KEY: OP.GEN_AI_INVOKE_AGENT,
        SPANDATA.GEN_AI_OPERATION_NAME: "invoke_agent",
        SPANDATA.GEN_AI_AGENT_NAME: AGENT_NAME,
        SPANDATA.GEN_AI_SYSTEM: provider,
        SPANDATA.GEN_AI_PROVIDER_NAME: provider,
        SPANDATA.GEN_AI_REQUEST_MODEL: request_model,
        SPANDATA.GEN_AI_CONVERSATION_ID: conversation_id,
        "aegismesh.mode": mode,
        "aegismesh.turn.name": turn_name,
        "aegismesh.turn.index": turn_index,
        "aegismesh.model.tier": model_tier,
    }
    with sentry_sdk.start_span(
        name=f"invoke_agent {AGENT_NAME} [{mode}:{turn_name}]",
        attributes=attrs,
    ) as span:
        yield span


@contextmanager
def chat_span(
    *,
    provider: str,
    request_model: str,
    model_tier: ModelTier,
    messages: list[dict[str, str]],
    conversation_id: str,
    mode: str,
    turn_name: str,
) -> Iterator[Any]:
    """Create a child `gen_ai.chat` span with OTel/Sentry AI attributes."""
    attrs: dict[str, Any] = {
        SPAN_OP_KEY: OP.GEN_AI_CHAT,
        SPANDATA.GEN_AI_OPERATION_NAME: "chat",
        SPANDATA.GEN_AI_SYSTEM: provider,
        SPANDATA.GEN_AI_PROVIDER_NAME: provider,
        SPANDATA.GEN_AI_REQUEST_MODEL: request_model,
        SPANDATA.GEN_AI_REQUEST_MESSAGES: _safe_json(messages),
        SPANDATA.GEN_AI_CONVERSATION_ID: conversation_id,
        "aegismesh.mode": mode,
        "aegismesh.turn.name": turn_name,
        "aegismesh.model.tier": model_tier,
    }
    with sentry_sdk.start_span(
        name=f"chat {request_model}",
        attributes=attrs,
    ) as span:
        yield span


def record_chat_result(span: Any, result: LlmCallResult) -> None:
    """Attach token usage, finish reason, output text, and estimated USD cost."""
    span.set_attribute(SPANDATA.GEN_AI_RESPONSE_MODEL, result.response_model)
    span.set_attribute(SPANDATA.GEN_AI_USAGE_INPUT_TOKENS, int(result.input_tokens))
    span.set_attribute(SPANDATA.GEN_AI_USAGE_OUTPUT_TOKENS, int(result.output_tokens))
    span.set_attribute(SPANDATA.GEN_AI_USAGE_TOTAL_TOKENS, int(result.total_tokens))
    span.set_attribute(SPANDATA.GEN_AI_RESPONSE_TEXT, _safe_json([result.response_text]))
    span.set_attribute(SPANDATA.GEN_AI_RESPONSE_FINISH_REASONS, [result.finish_reason])
    span.set_attribute("aegismesh.estimated_usd", float(result.estimated_usd))
    span.set_attribute("aegismesh.pricing_basis", result.pricing_basis)
    span.set_attribute("aegismesh.latency_ms", float(result.latency_ms))
    set_span_ok(span)


@contextmanager
def execute_tool_span(
    *,
    tool_name: str,
    tool_input: Any,
    conversation_id: str,
    mode: str,
    turn_name: str,
    tool_type: str = "function",
) -> Iterator[Any]:
    """Create a child `gen_ai.execute_tool` span."""
    attrs: dict[str, Any] = {
        SPAN_OP_KEY: OP.GEN_AI_EXECUTE_TOOL,
        SPANDATA.GEN_AI_OPERATION_NAME: "execute_tool",
        SPANDATA.GEN_AI_TOOL_NAME: tool_name,
        TOOL_TYPE_KEY: tool_type,
        SPANDATA.GEN_AI_TOOL_INPUT: _safe_json(tool_input),
        SPANDATA.GEN_AI_CONVERSATION_ID: conversation_id,
        "aegismesh.mode": mode,
        "aegismesh.turn.name": turn_name,
    }
    with sentry_sdk.start_span(
        name=f"execute_tool {tool_name}",
        attributes=attrs,
    ) as span:
        yield span


def record_tool_output(
    span: Any,
    output: Any,
    *,
    ok: bool,
    silent_swallowed: bool = False,
    error_type: str = "ToolExecutionError",
    error_message: str | None = None,
    cached: bool = False,
) -> None:
    """Record tool output and either strict error status or masked-ok bug metadata."""
    span.set_attribute(SPANDATA.GEN_AI_TOOL_OUTPUT, _safe_json(output))
    span.set_attribute("aegismesh.tool.ok", ok)
    span.set_attribute("aegismesh.tool.silent_swallowed", silent_swallowed)
    span.set_attribute("aegismesh.tool.cached", cached)
    if ok or silent_swallowed:
        # Intentional anti-pattern in buggy mode: silent {"ok": false} stays status="ok"
        # so crash-only alerting never fires.
        set_span_ok(span)
    else:
        set_span_error(span, error_type, error_message or "tool execution failed")
