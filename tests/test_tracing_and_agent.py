"""Real end-to-end tests using an in-memory Sentry v3 Transport (zero mocking)."""

from __future__ import annotations

import json
from typing import Any

import pytest
import sentry_sdk
from sentry_sdk.transport import Transport

from aegismesh_sentry.agent import (
    compute_deltas,
    execute_tool_run_sql,
    run_agent,
)
from aegismesh_sentry.cli import main as cli_main
from aegismesh_sentry.db import (
    EXPECTED_TOTAL_NET_USD,
    SQL_BROKEN_COLUMN_ATTEMPT_1,
    SQL_FANOUT_BROKEN,
    SQL_FANOUT_REPAIRED,
    build_revenue_db,
    ground_truth_revenue,
    verify_revenue_sql,
)
from aegismesh_sentry.providers import ReplayProvider
from aegismesh_sentry.tracing import conversation_scope, flush_sentry, init_sentry


class InMemorySentryTransport(Transport):
    """Captures actual serialized Sentry v3 span envelopes in memory."""

    def __init__(self) -> None:
        self.envelopes: list[Any] = []

    def capture_envelope(self, envelope: Any) -> None:
        self.envelopes.append(envelope)

    def flush(self, timeout: float, callback: Any = None) -> None:
        del timeout, callback

    def kill(self) -> None:
        pass

    def reset(self) -> None:
        self.envelopes.clear()

    def spans(self) -> list[dict[str, Any]]:
        collected: list[dict[str, Any]] = []
        for env in self.envelopes:
            for item in env.items:
                if item.headers.get("type") == "span":
                    payload = json.loads(item.payload.get_bytes().decode("utf-8"))
                    collected.extend(payload.get("items", []))
        return collected


def _attr(span: dict[str, Any], key: str) -> Any:
    """Unwrap typed Sentry v2 span envelope attribute values."""
    raw = span.get("attributes", {}).get(key)
    if isinstance(raw, dict) and "value" in raw:
        return raw["value"]
    return raw


@pytest.fixture()
def sentry_capture() -> InMemorySentryTransport:
    transport = InMemorySentryTransport()
    active = init_sentry(
        dsn="https://public@example.invalid/42",
        transport=transport,
        environment="test",
        traces_sample_rate=1.0,
        capture_llm_io=True,
    )
    assert active is True
    return transport


def test_sqlite_fanout_reproduction_and_exact_fix() -> None:
    conn = build_revenue_db()
    try:
        truth_regions, truth_total = ground_truth_revenue(conn)
        assert truth_total == EXPECTED_TOTAL_NET_USD == 1075.00
        assert truth_regions["us-east"].net_revenue == 300.00
        assert truth_regions["eu-west"].net_revenue == 200.00
        assert truth_regions["ap-south"].net_revenue == 575.00

        broken_report = verify_revenue_sql(conn, SQL_FANOUT_BROKEN)
        assert broken_report.passed is False
        assert broken_report.actual_total_net == 2110.00
        assert broken_report.inflation_delta == 1035.00

        fixed_report = verify_revenue_sql(conn, SQL_FANOUT_REPAIRED)
        assert fixed_report.passed is True
        assert fixed_report.actual_total_net == 1075.00
        assert fixed_report.inflation_delta == 0.00
        assert fixed_report.actual_by_region == truth_regions
        assert len(fixed_report.query_plan) >= 1
    finally:
        conn.close()


def test_fixed_trace_hierarchy_attributes_and_conversation_cleanup(
    sentry_capture: InMemorySentryTransport,
) -> None:
    provider = ReplayProvider()
    conv_id = "conv-fixed-pytest-001"

    assert sentry_sdk.get_current_scope().get_conversation_id() is None
    metrics = run_agent("fixed", provider, conversation_id=conv_id)
    flush_sentry(timeout=2.0)

    # Conversation ID must be cleaned up after run completes.
    assert sentry_sdk.get_current_scope().get_conversation_id() is None

    spans = sentry_capture.spans()
    assert len(spans) > 0

    # Every emitted span must carry the exact same conversation ID.
    for sp in spans:
        assert _attr(sp, "gen_ai.conversation.id") == conv_id

    roots = [sp for sp in spans if _attr(sp, "sentry.op") == "gen_ai.invoke_agent"]
    chats = [sp for sp in spans if _attr(sp, "sentry.op") == "gen_ai.chat"]
    tools = [sp for sp in spans if _attr(sp, "sentry.op") == "gen_ai.execute_tool"]

    assert len(roots) == 3
    assert len(chats) == 3
    assert len(tools) == 3

    root_ids = {sp["span_id"] for sp in roots}
    for sp in roots:
        assert sp["is_segment"] is True
        assert _attr(sp, "gen_ai.agent.name") == "aegismesh-sql-fanout-debugger"
        assert _attr(sp, "gen_ai.system") == "replay"
        assert _attr(sp, "gen_ai.request.model") in {"gpt-4o", "gpt-4o-mini"}
        assert sp["status"] == "ok"

    for sp in chats:
        assert sp["parent_span_id"] in root_ids
        assert _attr(sp, "gen_ai.request.model")
        assert _attr(sp, "gen_ai.response.model")
        assert _attr(sp, "gen_ai.usage.input_tokens") > 0
        assert _attr(sp, "gen_ai.usage.output_tokens") > 0
        assert (
            _attr(sp, "gen_ai.usage.total_tokens")
            == _attr(sp, "gen_ai.usage.input_tokens") + _attr(sp, "gen_ai.usage.output_tokens")
        )
        assert _attr(sp, "gen_ai.request.messages")
        assert _attr(sp, "gen_ai.response.text")
        assert _attr(sp, "gen_ai.response.finish_reasons") == ["stop"]
        assert _attr(sp, "aegismesh.estimated_usd") > 0

    for sp in tools:
        assert sp["parent_span_id"] in root_ids
        assert _attr(sp, "gen_ai.tool.name") in {
            "inspect_schema",
            "run_sql_query",
            "verify_revenue_patch",
        }
        assert _attr(sp, "gen_ai.tool.type") == "function"
        assert _attr(sp, "gen_ai.tool.input")
        assert _attr(sp, "gen_ai.tool.output")
        assert sp["status"] == "ok"

    assert metrics.verification_passed is True
    assert metrics.reported_total_net_usd == 1075.00
    assert metrics.duplicate_schema_calls == 0
    assert metrics.schema_cache_hits == 2
    assert metrics.broken_tool_loops == 0
    assert metrics.actual_api_spend_usd == 0.0


def test_buggy_vs_fixed_hidden_bugs_and_deltas(
    sentry_capture: InMemorySentryTransport,
) -> None:
    provider = ReplayProvider()
    buggy = run_agent("buggy", provider, conversation_id="conv-buggy-pytest-001")
    flush_sentry(timeout=2.0)
    buggy_spans = sentry_capture.spans()

    # Bug #1 check: silent {"ok": false} failures stay status="ok" in buggy mode!
    buggy_tools = [sp for sp in buggy_spans if _attr(sp, "sentry.op") == "gen_ai.execute_tool"]
    masked_failures = [
        sp for sp in buggy_tools if _attr(sp, "aegismesh.tool.silent_swallowed") is True
    ]
    assert len(masked_failures) == 2
    for sp in masked_failures:
        assert sp["status"] == "ok"
        assert "no such column" in _attr(sp, "gen_ai.tool.output")

    # Bug #3 check: 3 uncached inspect_schema tool spans.
    schema_spans = [sp for sp in buggy_tools if _attr(sp, "gen_ai.tool.name") == "inspect_schema"]
    assert len(schema_spans) == 3

    sentry_capture.reset()
    fixed = run_agent("fixed", provider, conversation_id="conv-fixed-pytest-002")
    flush_sentry(timeout=2.0)
    deltas = compute_deltas(buggy, fixed)

    assert buggy.reported_total_net_usd == 2110.00
    assert buggy.verification_passed is False
    assert fixed.reported_total_net_usd == 1075.00
    assert fixed.verification_passed is True

    # Strict improvements across every single axis.
    assert fixed.total_tokens < buggy.total_tokens
    assert 5.0 <= deltas.token_bloat_ratio_buggy_vs_fixed <= 8.5
    assert fixed.total_tool_calls < buggy.total_tool_calls
    assert fixed.duplicate_schema_calls < buggy.duplicate_schema_calls
    assert fixed.broken_tool_loops < buggy.broken_tool_loops
    assert fixed.silent_error_spans_masked_ok == 0
    assert fixed.estimated_usd < buggy.estimated_usd
    assert deltas.revenue_error_fixed_usd == 1035.00

    # Bug #4 fix check: fixed routes triage/audit to lightweight tier, patch to flagship.
    assert all(v.startswith("flagship:") for v in buggy.model_tiers_used.values())
    assert fixed.model_tiers_used["triage"].startswith("lightweight:")
    assert fixed.model_tiers_used["patch_and_verify"].startswith("flagship:")
    assert fixed.model_tiers_used["audit_signoff"].startswith("lightweight:")


def test_strict_tool_error_marks_span_error_and_internal_error_detail(
    sentry_capture: InMemorySentryTransport,
) -> None:
    conn = build_revenue_db()
    try:
        with conversation_scope("conv-strict-err-001"):
            with sentry_sdk.start_span(
                name="invoke_agent error_check",
                attributes={"sentry.op": "gen_ai.invoke_agent"},
            ):
                res = execute_tool_run_sql(
                    conn,
                    {"sql": SQL_BROKEN_COLUMN_ATTEMPT_1, "explain": True},
                    conversation_id="conv-strict-err-001",
                    mode="fixed",
                    turn_name="triage",
                    strict=True,
                )
        flush_sentry(timeout=2.0)

        assert res.ok is False
        assert res.silent_swallowed is False
        assert "no such column: net_rev" in (res.error or "")

        tool_spans = [
            sp for sp in sentry_capture.spans() if _attr(sp, "sentry.op") == "gen_ai.execute_tool"
        ]
        assert len(tool_spans) == 1
        assert tool_spans[0]["status"] == "error"
        assert _attr(tool_spans[0], "sentry.status_detail") == "internal_error"
        assert _attr(tool_spans[0], "otel.status_code") == "ERROR"
        assert _attr(tool_spans[0], "error.type") == "OperationalError"
    finally:
        conn.close()


def test_cli_offline_without_dsn_writes_valid_report(
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("SENTRY_DSN", raising=False)
    out_file = tmp_path / "report.json"
    rc = cli_main(["run", "--mode", "both", "--provider", "replay", "--out", str(out_file)])
    assert rc == 0
    assert out_file.exists()
    data = json.loads(out_file.read_text(encoding="utf-8"))
    assert data["provider"] == "replay"
    assert data["buggy"]["reported_total_net_usd"] == 2110.0
    assert data["fixed"]["reported_total_net_usd"] == 1075.0
    assert data["deltas"]["broken_tool_loops_eliminated"] == 2
