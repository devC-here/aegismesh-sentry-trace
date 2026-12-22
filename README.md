# aegismesh-sentry-trace

Standalone OpenTelemetry / **Sentry AI Agent Monitoring** demo comparing a `buggy` vs. `fixed` 3-turn **SQLite Revenue-Fanout SRE Incident Debugger Agent**. Built for the DEV Sentry Agent Tracing Challenge (`#sentrychallenge`).

## What It Demonstrates

A real in-memory SQLite database (`orders`, `order_items`, `refunds` across `us-east`, `eu-west`, and `ap-south`) exhibits a many-to-many cartesian join fan-out plus an unfiltered cancelled order (`order_id=104`, `$500.00`):

- Naive multi-table `JOIN` reports **`$2,110.00`** net revenue (inflated by **`+$1,035.00`**).
- Pre-aggregated CTE repair (`item_totals` + `refund_totals`, excluding `cancelled`) produces exact **`$1,075.00`** (`ap-south: $575.00`, `eu-west: $200.00`, `us-east: $300.00`).

Each run stitches 3 turns (`triage` → `patch_and_verify` → `audit_signoff`) under a single `gen_ai.conversation.id`:

| Bug Hidden in `buggy` Mode | Fix in `fixed` Mode |
| :--- | :--- |
| 1. Silent `{"ok": false, "error": "no such column: net_rev"}` retry loop returning span `status="ok"` | Strict Pydantic v2 validation + explicit `span.status = "error"` (`sentry.status_detail = "internal_error"`, `otel.status_code = "ERROR"`) |
| 2. Raw full-table CSV dump + uncompacted history amplification (`6.54×` token bloat) | Pinned semantic summaries only — zero raw table dumps echoed across turns |
| 3. Duplicate uncached `inspect_schema` calls repeated in all 3 turns | Cross-turn schema cache (1 lookup, 2 cache hits) |
| 4. Trivial triage & audit formatting turns routed to flagship `gpt-4o` | Model-tier routing: `lightweight` (`gpt-4o-mini`) for triage/audit, `flagship` (`gpt-4o`) only for SQL patch synthesis & verification |

## Verified `sentry-sdk==3.1.0` Instrumentation

This project introspects and targets **`sentry-sdk==3.1.0`** directly (no stale v2 APIs):

- Spans use `sentry_sdk.start_span(name=..., attributes=...)` (`start_transaction` and `op=` kwarg were removed in v3).
- Operation types emit both `"sentry.op": OP.GEN_AI_*` and `"gen_ai.operation.name"`:
  - Root segment span: `gen_ai.invoke_agent` (`gen_ai.agent.name`, `gen_ai.system`, `gen_ai.request.model`, `gen_ai.conversation.id`)
  - Child LLM span: `gen_ai.chat` (`gen_ai.request.model`, `gen_ai.response.model`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens`, `gen_ai.usage.total_tokens`, `gen_ai.request.messages`, `gen_ai.response.text`, `gen_ai.response.finish_reasons`)
  - Child tool span: `gen_ai.execute_tool` (`gen_ai.tool.name`, `gen_ai.tool.input`, `gen_ai.tool.output`, `gen_ai.tool.type`)
- Conversation stitching uses `sentry_sdk.ai.utils.set_conversation_id(id)` and cleans up via `scope.remove_conversation_id()` inside `try`/`finally`.
- Payload capture uses `data_collection={"gen_ai": {"inputs": ..., "outputs": ...}}` (`send_default_pii` was removed in v3).
- `Span.status` accepts only `"ok"` or `"error"` in v3; explicit failure detail is stored alongside in `"sentry.status_detail": "internal_error"` and `"otel.status_code": "ERROR"`.

## Quickstart (`uv`)

```powershell
uv venv .venv --python 3.12
uv pip install --python .venv\Scripts\python.exe "sentry-sdk>=2.20" "pydantic>=2" "pytest>=8" "python-dotenv>=1"
uv pip install --python .venv\Scripts\python.exe --no-deps -e .
Copy-Item .env.example .env  # Optional: add SENTRY_DSN (and optional live LLM keys)
```

### Run & Generate Report

```powershell
# Default offline-safe deterministic replay (writes trace_report.json, streams to Sentry if SENTRY_DSN is set)
.venv\Scripts\python -m aegismesh_sentry.cli run --mode both --provider replay --out trace_report.json

# Optional live zero-bloat stdlib REST providers (env vars only):
# --provider gemini | openai | groq | ollama
```

### Run Tests

```powershell
$env:OPENBLAS_NUM_THREADS = "1"
.venv\Scripts\pytest -v
```

Tests attach a real in-memory `sentry_sdk.transport.Transport` subclass capturing actual serialized `application/vnd.sentry.items.span.v2+json` envelopes (zero SDK mocking) and verify span hierarchy, `gen_ai.conversation.id` propagation and cleanup, strict `error` / `internal_error` failure spans, SQLite `$2,110.00` → `$1,075.00` accuracy, and all `buggy` vs. `fixed` deltas.

## Verified Replay Metrics (`trace_report.json`)

> **Transparency note:** Default `--provider replay` executes locally with **`$0.00` actual API spend**. All `estimated_usd` figures use documented published-tier rates (`gpt-4o`: `$2.50` / `$10.00` per 1M input/output tokens; `gpt-4o-mini`: `$0.15` / `$0.60` per 1M) so traces quantify bloat and tier routing honestly (`pricing_basis: "published_tier_estimate_usd_per_1m_tokens_not_actual_spend"`).

| Metric | `buggy` | `fixed` | Delta |
| :--- | ---: | ---: | ---: |
| Conversation ID | `aegismesh-buggy-cec239f9baeb` | `aegismesh-fixed-85b3a85c60a6` | 3 turns stitched each |
| Latency (ms) | `6.848` | `3.722` | **`-45.65%`** |
| LLM Calls | `5` | `3` | `-2` |
| Tool Calls | `7` | `3` | **`-4`** |
| `inspect_schema` Lookups / Duplicates | `3` / `2` | `1` / `0` (`2` cache hits) | **`-2` duplicates** |
| Broken Tool Loops / Masked `ok` | `2` / `2` | `0` / `0` | **`-2` eliminated** |
| Input / Output / Total Tokens | `5,913` / `300` / `6,213` | `762` / `188` / `950` | **`-84.71%` (`6.54×` bloat)** |
| Estimated USD (published-tier) | `$0.017783` | `$0.001347` | **`-92.43%` (`13.2×` cheaper)** |
| Model Tiers (`triage` / `patch` / `audit`) | `flagship` / `flagship` / `flagship` | `lightweight` / `flagship` / `lightweight` | Routed |
| Reported SQLite Net Revenue | `$2,110.00` (FAIL) | **`$1,075.00` (PASS)** | **`$1,035.00` fixed** |
