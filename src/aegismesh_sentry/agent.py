"""3-turn SQLite revenue-fanout SRE debugger agent (`buggy` vs `fixed`)."""

from __future__ import annotations

import json
import sqlite3
import time
import uuid
from typing import Any

from pydantic import ValidationError

from .db import (
    EXPECTED_TOTAL_NET_USD,
    SQL_BROKEN_COLUMN_ATTEMPT_1,
    SQL_BROKEN_COLUMN_ATTEMPT_2,
    SQL_FANOUT_BROKEN,
    SQL_FANOUT_REPAIRED,
    build_revenue_db,
    compute_audit_sha256,
    dump_raw_tables_csv,
    ground_truth_revenue,
    inspect_schema,
    rows_to_region_summary,
    run_read_query,
    sql_unified_diff,
    verify_revenue_sql,
)
from .models import (
    ComparisonDeltas,
    ExecuteSqlInput,
    InspectSchemaInput,
    ModelTier,
    RegionSummary,
    RunMetrics,
    RunMode,
    ToolExecutionResult,
    TurnMetrics,
    VerifyRevenuePatchInput,
)
from .pricing import PRICING_BASIS
from .providers import LlmProvider
from .tracing import (
    chat_span,
    conversation_scope,
    execute_tool_span,
    invoke_agent_span,
    record_chat_result,
    record_tool_output,
    set_span_error,
    set_span_ok,
)


def _compact_schema_summary(schema: dict[str, Any]) -> str:
    parts: list[str] = []
    for table, meta in schema["tables"].items():
        cols = ", ".join(f"{c['name']}:{c['type']}" for c in meta["columns"])
        fks = ", ".join(
            f"{fk['from']}->{fk['to_table']}.{fk['to_column']}" for fk in meta["foreign_keys"]
        )
        fk_note = f" | fk=[{fks}]" if fks else ""
        parts.append(f"{table}({meta['row_count']} rows): {cols}{fk_note}")
    return "\n".join(parts)


def execute_tool_inspect_schema(
    conn: sqlite3.Connection,
    raw_args: dict[str, Any],
    *,
    conversation_id: str,
    mode: RunMode,
    turn_name: str,
    strict: bool,
) -> ToolExecutionResult:
    t0 = time.perf_counter()
    with execute_tool_span(
        tool_name="inspect_schema",
        tool_input=raw_args,
        conversation_id=conversation_id,
        mode=mode,
        turn_name=turn_name,
    ) as span:
        try:
            args = InspectSchemaInput.model_validate(raw_args)
            schema = inspect_schema(conn, tables=args.tables)
            latency_ms = round((time.perf_counter() - t0) * 1000.0, 3)
            output = {"ok": True, "schema": schema}
            record_tool_output(span, output, ok=True)
            return ToolExecutionResult(
                ok=True,
                tool_name="inspect_schema",
                payload=output,
                latency_ms=latency_ms,
            )
        except (ValidationError, sqlite3.Error, ValueError) as exc:
            latency_ms = round((time.perf_counter() - t0) * 1000.0, 3)
            output = {"ok": False, "error": str(exc)}
            record_tool_output(
                span,
                output,
                ok=False,
                silent_swallowed=not strict,
                error_type=type(exc).__name__,
                error_message=str(exc),
            )
            return ToolExecutionResult(
                ok=False,
                tool_name="inspect_schema",
                payload=output,
                error=str(exc),
                silent_swallowed=not strict,
                latency_ms=latency_ms,
            )


def execute_tool_run_sql(
    conn: sqlite3.Connection,
    raw_args: dict[str, Any],
    *,
    conversation_id: str,
    mode: RunMode,
    turn_name: str,
    strict: bool,
) -> ToolExecutionResult:
    t0 = time.perf_counter()
    with execute_tool_span(
        tool_name="run_sql_query",
        tool_input=raw_args,
        conversation_id=conversation_id,
        mode=mode,
        turn_name=turn_name,
    ) as span:
        try:
            args = ExecuteSqlInput.model_validate(raw_args)
            rows, plan, query_ms = run_read_query(conn, args.sql, explain=args.explain)
            latency_ms = round((time.perf_counter() - t0) * 1000.0, 3)
            output = {
                "ok": True,
                "row_count": len(rows),
                "rows": rows,
                "query_plan": plan,
                "query_ms": query_ms,
            }
            record_tool_output(span, output, ok=True)
            return ToolExecutionResult(
                ok=True,
                tool_name="run_sql_query",
                payload=output,
                latency_ms=latency_ms,
            )
        except (ValidationError, sqlite3.Error, ValueError) as exc:
            latency_ms = round((time.perf_counter() - t0) * 1000.0, 3)
            # In buggy mode, silently returning {"ok": false} with span status="ok"
            # hides broken retry loops from crash-only monitoring!
            output = {"ok": False, "error": str(exc)}
            record_tool_output(
                span,
                output,
                ok=False,
                silent_swallowed=not strict,
                error_type=type(exc).__name__,
                error_message=str(exc),
            )
            return ToolExecutionResult(
                ok=False,
                tool_name="run_sql_query",
                payload=output,
                error=str(exc),
                silent_swallowed=not strict,
                latency_ms=latency_ms,
            )


def execute_tool_verify_patch(
    conn: sqlite3.Connection,
    raw_args: dict[str, Any],
    *,
    conversation_id: str,
    mode: RunMode,
    turn_name: str,
) -> ToolExecutionResult:
    t0 = time.perf_counter()
    with execute_tool_span(
        tool_name="verify_revenue_patch",
        tool_input=raw_args,
        conversation_id=conversation_id,
        mode=mode,
        turn_name=turn_name,
    ) as span:
        try:
            args = VerifyRevenuePatchInput.model_validate(raw_args)
            report = verify_revenue_sql(
                conn,
                args.sql,
                expected_total_net=args.expected_total_net,
            )
            latency_ms = round((time.perf_counter() - t0) * 1000.0, 3)
            output = {"ok": report.passed, "report": report.model_dump()}
            record_tool_output(
                span,
                output,
                ok=report.passed,
                silent_swallowed=False,
                error_type="RevenueAssertionError",
                error_message=None if report.passed else report.summary,
            )
            return ToolExecutionResult(
                ok=report.passed,
                tool_name="verify_revenue_patch",
                payload=output,
                error=None if report.passed else report.summary,
                latency_ms=latency_ms,
            )
        except (ValidationError, sqlite3.Error, ValueError) as exc:
            latency_ms = round((time.perf_counter() - t0) * 1000.0, 3)
            output = {"ok": False, "error": str(exc)}
            record_tool_output(
                span,
                output,
                ok=False,
                silent_swallowed=False,
                error_type=type(exc).__name__,
                error_message=str(exc),
            )
            return ToolExecutionResult(
                ok=False,
                tool_name="verify_revenue_patch",
                payload=output,
                error=str(exc),
                latency_ms=latency_ms,
            )


def _run_chat_call(
    provider: LlmProvider,
    *,
    messages: list[dict[str, str]],
    tier: ModelTier,
    replay_response: str,
    conversation_id: str,
    mode: RunMode,
    turn_name: str,
):
    model = provider.resolve_model(tier)
    with chat_span(
        provider=provider.name,
        request_model=model,
        model_tier=tier,
        messages=messages,
        conversation_id=conversation_id,
        mode=mode,
        turn_name=turn_name,
    ) as span:
        result = provider.chat(
            messages=messages,
            tier=tier,
            replay_response=replay_response,
        )
        record_chat_result(span, result)
        return result


def _run_buggy(
    conn: sqlite3.Connection,
    provider: LlmProvider,
    conversation_id: str,
) -> RunMetrics:
    """Execute the 3-turn agent demonstrating 4 real hidden production bugs."""
    t_run0 = time.perf_counter()
    raw_csv_dump = dump_raw_tables_csv(conn)
    truth_regions, truth_total = ground_truth_revenue(conn)
    turns: list[TurnMetrics] = []
    history: list[dict[str, str]] = [
        {
            "role": "system",
            "content": (
                "You are an autonomous SRE SQL incident debugger with full database inspection "
                "privileges. Never assume schema columns; always inspect full raw table dumps, "
                "query plans, foreign-key definitions, historical incident notes, and regional "
                "subtotals verbatim before responding. Preserve every prior message, SQL error, "
                "row payload, and CSV table export intact in every single turn so nothing is "
                "ever lost between debugging steps. When a tool returns a JSON object, inspect "
                "its fields and retry SQL variants until a query executes without raising a "
                "Python exception. Produce a detailed narrative for operators."
            ),
        }
    ]

    model_tiers_used: dict[str, str] = {}
    reported_by_region: dict[str, RegionSummary] = {}
    reported_total = 0.0
    broken_loops = 0
    silent_masked = 0
    total_schema_lookups = 0
    total_tool_calls = 0
    total_llm_calls = 0
    final_postmortem = ""

    # --- Turn 1: triage (routes to flagship, dumps raw CSV, 2 silent broken retries!) ---
    turn_name = "triage"
    tier: ModelTier = "flagship"
    model = provider.resolve_model(tier)
    model_tiers_used[turn_name] = f"{tier}:{model}"
    t0 = time.perf_counter()
    with invoke_agent_span(
        mode="buggy",
        turn_name=turn_name,
        turn_index=1,
        provider=provider.name,
        request_model=model,
        model_tier=tier,
        conversation_id=conversation_id,
    ) as root:
        t1_llm = 0
        t1_tools = 0
        t1_in = 0
        t1_out = 0
        t1_cost = 0.0
        t1_broken = 0

        # Bug #3: uncached schema lookup #1.
        s1 = execute_tool_inspect_schema(
            conn,
            {},
            conversation_id=conversation_id,
            mode="buggy",
            turn_name=turn_name,
            strict=False,
        )
        t1_tools += 1
        total_schema_lookups += 1

        # Bug #2: raw full-table CSV dump + full JSON schema appended to history.
        history.append(
            {
                "role": "user",
                "content": (
                    "INCIDENT: Finance dashboard revenue spike after deploying multi-table "
                    "orders/order_items/refunds report. Diagnose and report totals.\n"
                    f"FULL_SCHEMA_JSON:\n{json.dumps(s1.payload)}\n"
                    f"RAW_DATABASE_CSV_EXPORT:\n{raw_csv_dump}"
                ),
            }
        )

        # Bug #1: silent JSON {"ok": false, "error": "no such column: net_rev"} retry loop!
        r1a = execute_tool_run_sql(
            conn,
            {"sql": SQL_BROKEN_COLUMN_ATTEMPT_1, "explain": True},
            conversation_id=conversation_id,
            mode="buggy",
            turn_name=turn_name,
            strict=False,
        )
        t1_tools += 1
        if not r1a.ok:
            t1_broken += 1
            broken_loops += 1
            silent_masked += int(r1a.silent_swallowed)

        c1a = _run_chat_call(
            provider,
            messages=list(history),
            tier=tier,
            replay_response=(
                f"Attempt 1 SQL failed softly: {json.dumps(r1a.payload)}. "
                f"Retrying with alias o.net_revenue on orders table: {SQL_BROKEN_COLUMN_ATTEMPT_2}"
            ),
            conversation_id=conversation_id,
            mode="buggy",
            turn_name=turn_name,
        )
        t1_llm += 1
        t1_in += c1a.input_tokens
        t1_out += c1a.output_tokens
        t1_cost += c1a.estimated_usd
        history.append({"role": "assistant", "content": c1a.response_text})
        history.append(
            {
                "role": "user",
                "content": f"TOOL_RESULT_JSON:\n{json.dumps(r1a.payload)}",
            }
        )

        # Retry #2: second hallucinated column also masked as status="ok"!
        r1b = execute_tool_run_sql(
            conn,
            {"sql": SQL_BROKEN_COLUMN_ATTEMPT_2, "explain": True},
            conversation_id=conversation_id,
            mode="buggy",
            turn_name=turn_name,
            strict=False,
        )
        t1_tools += 1
        if not r1b.ok:
            t1_broken += 1
            broken_loops += 1
            silent_masked += int(r1b.silent_swallowed)

        c1b = _run_chat_call(
            provider,
            messages=list(history),
            tier=tier,
            replay_response=(
                f"Attempt 2 SQL failed softly: {json.dumps(r1b.payload)}. "
                "Falling back to direct multi-table JOIN across orders, order_items, and refunds."
            ),
            conversation_id=conversation_id,
            mode="buggy",
            turn_name=turn_name,
        )
        t1_llm += 1
        t1_in += c1b.input_tokens
        t1_out += c1b.output_tokens
        t1_cost += c1b.estimated_usd
        history.append({"role": "assistant", "content": c1b.response_text})

        # Fallback: naive fan-out JOIN executes without throwing, returning inflated $2,110.00!
        r1c = execute_tool_run_sql(
            conn,
            {"sql": SQL_FANOUT_BROKEN, "explain": True},
            conversation_id=conversation_id,
            mode="buggy",
            turn_name=turn_name,
            strict=False,
        )
        t1_tools += 1
        rows_1c = r1c.payload.get("rows", [])
        reported_by_region, reported_total = rows_to_region_summary(rows_1c)
        history.append(
            {
                "role": "user",
                "content": f"FALLBACK_SQL_RESULT:\n{json.dumps(r1c.payload)}",
            }
        )

        c1c = _run_chat_call(
            provider,
            messages=list(history),
            tier=tier,
            replay_response=(
                f"Triage complete after 2 silent SQL retries. Fallback JOIN executed cleanly "
                f"with no exception and returned total net_revenue=${reported_total:,.2f} "
                f"across regions={list(reported_by_region.keys())}. Proceeding to turn 2."
            ),
            conversation_id=conversation_id,
            mode="buggy",
            turn_name=turn_name,
        )
        t1_llm += 1
        t1_in += c1c.input_tokens
        t1_out += c1c.output_tokens
        t1_cost += c1c.estimated_usd
        history.append({"role": "assistant", "content": c1c.response_text})

        set_span_ok(root)
        t1_ms = round((time.perf_counter() - t0) * 1000.0, 3)
        turns.append(
            TurnMetrics(
                turn_index=1,
                turn_name=turn_name,
                conversation_id=conversation_id,
                model_tier=tier,
                request_model=model,
                response_model=c1c.response_model,
                llm_calls=t1_llm,
                tool_calls=t1_tools,
                schema_lookups=1,
                schema_cache_hits=0,
                broken_tool_loops=t1_broken,
                input_tokens=t1_in,
                output_tokens=t1_out,
                total_tokens=t1_in + t1_out,
                estimated_usd=round(t1_cost, 6),
                latency_ms=t1_ms,
                span_status="ok",
                summary=f"2 silent column-error loops masked ok; fallback JOIN returned inflated ${reported_total:,.2f}.",
            )
        )
        total_llm_calls += t1_llm
        total_tool_calls += t1_tools

    # --- Turn 2: patch_and_verify (duplicate schema lookup #2 + unverified naive SQL re-run!) ---
    turn_name = "patch_and_verify"
    tier = "flagship"
    model = provider.resolve_model(tier)
    model_tiers_used[turn_name] = f"{tier}:{model}"
    t0 = time.perf_counter()
    with invoke_agent_span(
        mode="buggy",
        turn_name=turn_name,
        turn_index=2,
        provider=provider.name,
        request_model=model,
        model_tier=tier,
        conversation_id=conversation_id,
    ) as root:
        # Bug #3: duplicate uncached schema lookup #2.
        s2 = execute_tool_inspect_schema(
            conn,
            {},
            conversation_id=conversation_id,
            mode="buggy",
            turn_name=turn_name,
            strict=False,
        )
        total_schema_lookups += 1
        r2 = execute_tool_run_sql(
            conn,
            {"sql": SQL_FANOUT_BROKEN, "explain": True},
            conversation_id=conversation_id,
            mode="buggy",
            turn_name=turn_name,
            strict=False,
        )
        reported_by_region, reported_total = rows_to_region_summary(r2.payload.get("rows", []))

        history.append(
            {
                "role": "user",
                "content": (
                    "Re-verify the report query and confirm all regional totals.\n"
                    f"DUPLICATE_SCHEMA_JSON:\n{json.dumps(s2.payload)}\n"
                    f"RERUN_RESULT_JSON:\n{json.dumps(r2.payload)}"
                ),
            }
        )
        c2 = _run_chat_call(
            provider,
            messages=list(history),
            tier=tier,
            replay_response=(
                f"Query re-ran without errors. Unverified regional net revenue totals sum to "
                f"${reported_total:,.2f} ({json.dumps({k: v.model_dump() for k, v in reported_by_region.items()})}). "
                "No independent ground-truth reconciliation was executed."
            ),
            conversation_id=conversation_id,
            mode="buggy",
            turn_name=turn_name,
        )
        history.append({"role": "assistant", "content": c2.response_text})
        set_span_ok(root)
        t2_ms = round((time.perf_counter() - t0) * 1000.0, 3)
        turns.append(
            TurnMetrics(
                turn_index=2,
                turn_name=turn_name,
                conversation_id=conversation_id,
                model_tier=tier,
                request_model=model,
                response_model=c2.response_model,
                llm_calls=1,
                tool_calls=2,
                schema_lookups=1,
                schema_cache_hits=0,
                broken_tool_loops=0,
                input_tokens=c2.input_tokens,
                output_tokens=c2.output_tokens,
                total_tokens=c2.total_tokens,
                estimated_usd=round(c2.estimated_usd, 6),
                latency_ms=t2_ms,
                span_status="ok",
                summary=f"Duplicate schema lookup #2 + unverified naive JOIN returned ${reported_total:,.2f}.",
            )
        )
        total_llm_calls += 1
        total_tool_calls += 2

    # --- Turn 3: audit_signoff (Bug #4: trivial formatting routed to flagship + schema #3!) ---
    turn_name = "audit_signoff"
    tier = "flagship"
    model = provider.resolve_model(tier)
    model_tiers_used[turn_name] = f"{tier}:{model}"
    t0 = time.perf_counter()
    with invoke_agent_span(
        mode="buggy",
        turn_name=turn_name,
        turn_index=3,
        provider=provider.name,
        request_model=model,
        model_tier=tier,
        conversation_id=conversation_id,
    ) as root:
        # Bug #3: duplicate uncached schema lookup #3.
        s3 = execute_tool_inspect_schema(
            conn,
            {},
            conversation_id=conversation_id,
            mode="buggy",
            turn_name=turn_name,
            strict=False,
        )
        total_schema_lookups += 1
        history.append(
            {
                "role": "user",
                "content": (
                    "Format the incident sign-off summary including schema confirmation.\n"
                    f"DUPLICATE_SCHEMA_JSON_3:\n{json.dumps(s3.payload)}"
                ),
            }
        )
        delta = round(reported_total - truth_total, 2)
        audit_hash = compute_audit_sha256(
            {
                "mode": "buggy",
                "sql": SQL_FANOUT_BROKEN,
                "reported_total_net_usd": reported_total,
                "expected_total_net_usd": truth_total,
                "verified": False,
            }
        )
        final_postmortem = (
            f"UNVERIFIED SIGNOFF (buggy): Reported net revenue ${reported_total:,.2f} "
            f"(actual ground truth ${truth_total:,.2f}, inflation delta {delta:+,.2f}). "
            f"Audit SHA-256: {audit_hash}"
        )
        c3 = _run_chat_call(
            provider,
            messages=list(history),
            tier=tier,
            replay_response=final_postmortem,
            conversation_id=conversation_id,
            mode="buggy",
            turn_name=turn_name,
        )
        final_postmortem = c3.response_text
        set_span_ok(root)
        t3_ms = round((time.perf_counter() - t0) * 1000.0, 3)
        turns.append(
            TurnMetrics(
                turn_index=3,
                turn_name=turn_name,
                conversation_id=conversation_id,
                model_tier=tier,
                request_model=model,
                response_model=c3.response_model,
                llm_calls=1,
                tool_calls=1,
                schema_lookups=1,
                schema_cache_hits=0,
                broken_tool_loops=0,
                input_tokens=c3.input_tokens,
                output_tokens=c3.output_tokens,
                total_tokens=c3.total_tokens,
                estimated_usd=round(c3.estimated_usd, 6),
                latency_ms=t3_ms,
                span_status="ok",
                summary=f"Duplicate schema lookup #3 on flagship tier; unverified sign-off ${reported_total:,.2f}.",
            )
        )
        total_llm_calls += 1
        total_tool_calls += 1

    in_tok = sum(t.input_tokens for t in turns)
    out_tok = sum(t.output_tokens for t in turns)
    est_usd = round(sum(t.estimated_usd for t in turns), 6)
    total_ms = round((time.perf_counter() - t_run0) * 1000.0, 3)
    audit_sha = compute_audit_sha256(
        {
            "mode": "buggy",
            "sql": SQL_FANOUT_BROKEN,
            "reported_total_net_usd": reported_total,
            "expected_total_net_usd": truth_total,
            "verified": False,
        }
    )

    return RunMetrics(
        mode="buggy",
        provider=provider.name,
        conversation_id=conversation_id,
        turns_count=len(turns),
        total_latency_ms=total_ms,
        total_llm_calls=total_llm_calls,
        total_tool_calls=total_tool_calls,
        schema_lookups=total_schema_lookups,
        duplicate_schema_calls=max(0, total_schema_lookups - 1),
        schema_cache_hits=0,
        broken_tool_loops=broken_loops,
        silent_error_spans_masked_ok=silent_masked,
        strict_error_spans=0,
        input_tokens=in_tok,
        output_tokens=out_tok,
        total_tokens=in_tok + out_tok,
        estimated_usd=est_usd,
        pricing_basis="local_ollama_zero_api_cost" if provider.name == "ollama" else PRICING_BASIS,
        actual_api_spend_usd=0.0,
        model_tiers_used=model_tiers_used,
        reported_total_net_usd=reported_total,
        expected_total_net_usd=truth_total,
        inflation_delta_usd=round(reported_total - truth_total, 2),
        verification_passed=reported_by_region == truth_regions and abs(reported_total - truth_total) < 1e-6,
        reported_by_region=reported_by_region,
        audit_sha256=audit_sha,
        turns=turns,
        final_postmortem=final_postmortem,
    )


def _run_fixed(
    conn: sqlite3.Connection,
    provider: LlmProvider,
    conversation_id: str,
) -> RunMetrics:
    """Execute the optimized 3-turn agent fixing all 4 bugs + exact $1,075.00 verification."""
    t_run0 = time.perf_counter()
    schema_cache: dict[str, Any] = {}
    turns: list[TurnMetrics] = []
    model_tiers_used: dict[str, str] = {}
    total_schema_lookups = 0
    total_schema_cache_hits = 0
    total_tool_calls = 0
    total_llm_calls = 0
    strict_error_spans = 0

    system_prompt = (
        "SRE SQL debugger. Use compact pinned summaries only; never echo raw table CSV dumps. "
        "Reuse cached schema metadata across turns."
    )

    # --- Turn 1: triage (lightweight tier, caches schema, reproduces naive fanout + EXPLAIN) ---
    turn_name = "triage"
    tier: ModelTier = "lightweight"
    model = provider.resolve_model(tier)
    model_tiers_used[turn_name] = f"{tier}:{model}"
    t0 = time.perf_counter()
    with invoke_agent_span(
        mode="fixed",
        turn_name=turn_name,
        turn_index=1,
        provider=provider.name,
        request_model=model,
        model_tier=tier,
        conversation_id=conversation_id,
    ) as root:
        if "default" not in schema_cache:
            s1 = execute_tool_inspect_schema(
                conn,
                {},
                conversation_id=conversation_id,
                mode="fixed",
                turn_name=turn_name,
                strict=True,
            )
            schema_cache["default"] = s1.payload["schema"]
            total_schema_lookups += 1
            t1_schema_lookups = 1
            t1_cache_hits = 0
        else:
            total_schema_cache_hits += 1
            t1_schema_lookups = 0
            t1_cache_hits = 1

        compact_schema = _compact_schema_summary(schema_cache["default"])

        naive_res = execute_tool_run_sql(
            conn,
            {"sql": SQL_FANOUT_BROKEN, "explain": True},
            conversation_id=conversation_id,
            mode="fixed",
            turn_name=turn_name,
            strict=True,
        )
        if not naive_res.ok:
            strict_error_spans += 1
        naive_regions, naive_total = rows_to_region_summary(naive_res.payload["rows"])
        naive_plan = naive_res.payload["query_plan"]

        t1_messages = [
            {"role": "system", "content": system_prompt},
            {
                "role": "user",
                "content": (
                    f"Diagnose revenue inflation.\nSCHEMA:\n{compact_schema}\n"
                    f"NAIVE_TOTAL={naive_total:.2f}\nPLAN={'; '.join(naive_plan)}"
                ),
            },
        ]
        pinned_triage = (
            f"Root cause: cartesian join fanout (orders x order_items x refunds) + missing "
            f"status != 'cancelled' filter inflates net revenue to ${naive_total:,.2f} "
            f"(orders 101/105: 2 items x 2 refunds = 4x; order 104: cancelled $500 included). "
            f"Fix: pre-aggregate item_totals and refund_totals CTEs by order_id before joining."
        )
        c1 = _run_chat_call(
            provider,
            messages=t1_messages,
            tier=tier,
            replay_response=pinned_triage,
            conversation_id=conversation_id,
            mode="fixed",
            turn_name=turn_name,
        )
        set_span_ok(root)
        t1_ms = round((time.perf_counter() - t0) * 1000.0, 3)
        turns.append(
            TurnMetrics(
                turn_index=1,
                turn_name=turn_name,
                conversation_id=conversation_id,
                model_tier=tier,
                request_model=model,
                response_model=c1.response_model,
                llm_calls=1,
                tool_calls=2,
                schema_lookups=t1_schema_lookups,
                schema_cache_hits=t1_cache_hits,
                broken_tool_loops=0,
                input_tokens=c1.input_tokens,
                output_tokens=c1.output_tokens,
                total_tokens=c1.total_tokens,
                estimated_usd=round(c1.estimated_usd, 6),
                latency_ms=t1_ms,
                span_status="ok",
                summary=f"Schema cached once; reproduced fan-out ${naive_total:,.2f} with EXPLAIN QUERY PLAN.",
            )
        )
        total_llm_calls += 1
        total_tool_calls += 2

    # --- Turn 2: patch_and_verify (flagship ONLY here, schema cache hit, SQLite $1,075.00 assert) ---
    turn_name = "patch_and_verify"
    tier = "flagship"
    model = provider.resolve_model(tier)
    model_tiers_used[turn_name] = f"{tier}:{model}"
    t0 = time.perf_counter()
    with invoke_agent_span(
        mode="fixed",
        turn_name=turn_name,
        turn_index=2,
        provider=provider.name,
        request_model=model,
        model_tier=tier,
        conversation_id=conversation_id,
    ) as root:
        # Cross-turn schema cache hit — zero duplicate DB tool lookup!
        total_schema_cache_hits += 1
        root.set_attribute("aegismesh.schema.cache_hit", True)

        verify_res = execute_tool_verify_patch(
            conn,
            {"sql": SQL_FANOUT_REPAIRED, "expected_total_net": EXPECTED_TOTAL_NET_USD},
            conversation_id=conversation_id,
            mode="fixed",
            turn_name=turn_name,
        )
        if not verify_res.ok:
            strict_error_spans += 1
            set_span_error(root, "VerificationFailed", verify_res.error or "SQL verification failed")
        v_report = verify_res.payload["report"]
        verified_regions = {
            k: RegionSummary.model_validate(v) for k, v in v_report["actual_by_region"].items()
        }
        verified_total = float(v_report["actual_total_net"])
        verified_plan = list(v_report["query_plan"])

        t2_messages = [
            {"role": "system", "content": system_prompt},
            {
                "role": "user",
                "content": (
                    f"TRIAGE: {pinned_triage}\n"
                    f"CANDIDATE_SQL:\n{SQL_FANOUT_REPAIRED}\n"
                    f"VERIFIER={v_report['summary']}"
                ),
            },
        ]
        pinned_patch = (
            f"Patch verified in SQLite sandbox: exact net revenue ${verified_total:,.2f} "
            f"(delta vs ground truth: {v_report['inflation_delta']:+.2f}; "
            f"regions: us-east=${verified_regions['us-east'].net_revenue:.2f}, "
            f"eu-west=${verified_regions['eu-west'].net_revenue:.2f}, "
            f"ap-south=${verified_regions['ap-south'].net_revenue:.2f})."
        )
        c2 = _run_chat_call(
            provider,
            messages=t2_messages,
            tier=tier,
            replay_response=pinned_patch,
            conversation_id=conversation_id,
            mode="fixed",
            turn_name=turn_name,
        )
        if verify_res.ok:
            set_span_ok(root)
        t2_ms = round((time.perf_counter() - t0) * 1000.0, 3)
        turns.append(
            TurnMetrics(
                turn_index=2,
                turn_name=turn_name,
                conversation_id=conversation_id,
                model_tier=tier,
                request_model=model,
                response_model=c2.response_model,
                llm_calls=1,
                tool_calls=1,
                schema_lookups=0,
                schema_cache_hits=1,
                broken_tool_loops=0,
                input_tokens=c2.input_tokens,
                output_tokens=c2.output_tokens,
                total_tokens=c2.total_tokens,
                estimated_usd=round(c2.estimated_usd, 6),
                latency_ms=t2_ms,
                span_status="ok" if verify_res.ok else "error",
                summary=f"Schema cache hit; SQLite sandbox verified exact ${verified_total:,.2f}.",
            )
        )
        total_llm_calls += 1
        total_tool_calls += 1

    # --- Turn 3: audit_signoff (lightweight tier, schema cache hit, diff + plan + SHA-256) ---
    turn_name = "audit_signoff"
    tier = "lightweight"
    model = provider.resolve_model(tier)
    model_tiers_used[turn_name] = f"{tier}:{model}"
    t0 = time.perf_counter()
    with invoke_agent_span(
        mode="fixed",
        turn_name=turn_name,
        turn_index=3,
        provider=provider.name,
        request_model=model,
        model_tier=tier,
        conversation_id=conversation_id,
    ) as root:
        total_schema_cache_hits += 1
        root.set_attribute("aegismesh.schema.cache_hit", True)

        diff = sql_unified_diff(SQL_FANOUT_BROKEN, SQL_FANOUT_REPAIRED)
        audit_sha = compute_audit_sha256(
            {
                "mode": "fixed",
                "sql": SQL_FANOUT_REPAIRED,
                "reported_total_net_usd": verified_total,
                "expected_total_net_usd": EXPECTED_TOTAL_NET_USD,
                "verified": bool(v_report["passed"]),
                "regions": {k: v.model_dump() for k, v in sorted(verified_regions.items())},
            }
        )
        postmortem_text = (
            f"VERIFIED INCIDENT POST-MORTEM\n"
            f"- Before (naive JOIN): ${naive_total:,.2f} (delta +${naive_total - EXPECTED_TOTAL_NET_USD:,.2f})\n"
            f"- After (pre-aggregated CTEs): ${verified_total:,.2f} (exact match)\n"
            f"- Query plan: {len(verified_plan)} steps ({verified_plan[0] if verified_plan else 'n/a'})\n"
            f"- Diff lines: {len(diff.splitlines())}\n"
            f"- Audit SHA-256: {audit_sha}"
        )
        t3_messages = [
            {"role": "system", "content": system_prompt},
            {
                "role": "user",
                "content": (
                    f"Format concise audit sign-off.\nPATCH: {pinned_patch}\n"
                    f"SHA256={audit_sha}\nDIFF_PREVIEW:\n{diff[:600]}"
                ),
            },
        ]
        c3 = _run_chat_call(
            provider,
            messages=t3_messages,
            tier=tier,
            replay_response=postmortem_text,
            conversation_id=conversation_id,
            mode="fixed",
            turn_name=turn_name,
        )
        final_postmortem = c3.response_text
        set_span_ok(root)
        t3_ms = round((time.perf_counter() - t0) * 1000.0, 3)
        turns.append(
            TurnMetrics(
                turn_index=3,
                turn_name=turn_name,
                conversation_id=conversation_id,
                model_tier=tier,
                request_model=model,
                response_model=c3.response_model,
                llm_calls=1,
                tool_calls=0,
                schema_lookups=0,
                schema_cache_hits=1,
                broken_tool_loops=0,
                input_tokens=c3.input_tokens,
                output_tokens=c3.output_tokens,
                total_tokens=c3.total_tokens,
                estimated_usd=round(c3.estimated_usd, 6),
                latency_ms=t3_ms,
                span_status="ok",
                summary=f"Schema cache hit on lightweight tier; signed off ${verified_total:,.2f} (sha256={audit_sha[:12]}...).",
            )
        )
        total_llm_calls += 1

    in_tok = sum(t.input_tokens for t in turns)
    out_tok = sum(t.output_tokens for t in turns)
    est_usd = round(sum(t.estimated_usd for t in turns), 6)
    total_ms = round((time.perf_counter() - t_run0) * 1000.0, 3)
    # Keep unused naive_regions lint-clean.
    _ = naive_regions

    return RunMetrics(
        mode="fixed",
        provider=provider.name,
        conversation_id=conversation_id,
        turns_count=len(turns),
        total_latency_ms=total_ms,
        total_llm_calls=total_llm_calls,
        total_tool_calls=total_tool_calls,
        schema_lookups=total_schema_lookups,
        duplicate_schema_calls=max(0, total_schema_lookups - 1),
        schema_cache_hits=total_schema_cache_hits,
        broken_tool_loops=0,
        silent_error_spans_masked_ok=0,
        strict_error_spans=strict_error_spans,
        input_tokens=in_tok,
        output_tokens=out_tok,
        total_tokens=in_tok + out_tok,
        estimated_usd=est_usd,
        pricing_basis="local_ollama_zero_api_cost" if provider.name == "ollama" else PRICING_BASIS,
        actual_api_spend_usd=0.0,
        model_tiers_used=model_tiers_used,
        reported_total_net_usd=verified_total,
        expected_total_net_usd=EXPECTED_TOTAL_NET_USD,
        inflation_delta_usd=round(verified_total - EXPECTED_TOTAL_NET_USD, 2),
        verification_passed=bool(v_report["passed"]),
        reported_by_region=verified_regions,
        audit_sha256=audit_sha,
        turns=turns,
        final_postmortem=final_postmortem,
    )


def run_agent(
    mode: RunMode,
    provider: LlmProvider,
    conversation_id: str | None = None,
) -> RunMetrics:
    """Run one 3-turn SQLite revenue-fanout debugging conversation under Sentry tracing."""
    conv_id = conversation_id or f"aegismesh-{mode}-{uuid.uuid4().hex[:12]}"
    conn = build_revenue_db()
    try:
        with conversation_scope(conv_id):
            if mode == "buggy":
                return _run_buggy(conn, provider, conv_id)
            return _run_fixed(conn, provider, conv_id)
    finally:
        conn.close()


def compute_deltas(buggy: RunMetrics, fixed: RunMetrics) -> ComparisonDeltas:
    """Compute exact comparison deltas between buggy and fixed runs."""
    tok_red = (
        round((1.0 - fixed.total_tokens / buggy.total_tokens) * 100.0, 2)
        if buggy.total_tokens > 0
        else 0.0
    )
    tok_ratio = (
        round(buggy.total_tokens / fixed.total_tokens, 2)
        if fixed.total_tokens > 0
        else 0.0
    )
    cost_red = (
        round((1.0 - fixed.estimated_usd / buggy.estimated_usd) * 100.0, 2)
        if buggy.estimated_usd > 0
        else 0.0
    )
    cost_ratio = (
        round(buggy.estimated_usd / fixed.estimated_usd, 2)
        if fixed.estimated_usd > 0
        else 0.0
    )
    lat_red = (
        round((1.0 - fixed.total_latency_ms / buggy.total_latency_ms) * 100.0, 2)
        if buggy.total_latency_ms > 0
        else 0.0
    )
    return ComparisonDeltas(
        token_reduction_pct=tok_red,
        token_bloat_ratio_buggy_vs_fixed=tok_ratio,
        estimated_cost_reduction_pct=cost_red,
        estimated_cost_ratio_buggy_vs_fixed=cost_ratio,
        tool_calls_saved=buggy.total_tool_calls - fixed.total_tool_calls,
        duplicate_schema_calls_eliminated=(
            buggy.duplicate_schema_calls - fixed.duplicate_schema_calls
        ),
        broken_tool_loops_eliminated=buggy.broken_tool_loops - fixed.broken_tool_loops,
        silent_masked_errors_eliminated=(
            buggy.silent_error_spans_masked_ok - fixed.silent_error_spans_masked_ok
        ),
        latency_reduction_pct=lat_red,
        revenue_error_fixed_usd=round(
            abs(buggy.inflation_delta_usd) - abs(fixed.inflation_delta_usd), 2
        ),
    )
