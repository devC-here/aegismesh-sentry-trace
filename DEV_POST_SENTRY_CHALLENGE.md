---
title: "My SQL Debugging Agent Silently Reported $2,110 Instead of $1,075 — Until Sentry Agent Tracing Exposed 4 Hidden Bugs"
published: false
description: "Instrumenting a 3-turn SQLite revenue-fanout SRE agent with sentry-sdk 3.1.0 OpenTelemetry gen_ai.* spans revealed silent ok:false retry loops, 6.54x token bloat, duplicate schema lookups, and 13.2x cost amplification."
tags: sentrychallenge, ai, observability, python
---

*This is a submission for the [Sentry Agent Tracing Challenge](https://dev.to/sentry/sentry-agent-tracing-challenge-38lk).*

---

## What I Built

When an AI agent crashes with a `500` or an unhandled Python exception, classic error monitoring wakes you up immediately. When an agent **returns HTTP 200, writes a confident post-mortem, and silently overstates revenue by +$1,035.00**, crash-only alerting says everything is fine.

To expose that failure mode end-to-end, I built **`aegismesh-sentry-trace`** — a standalone Python 3.12+ companion to **[AegisMesh](https://devc-here.github.io/aegismesh/)**, my autonomous multi-agent SRE & data-remediation runtime. It runs a **3-turn SQLite revenue-fanout debugger agent** (`aegismesh-sql-fanout-debugger`) across two side-by-side modes:

- **Turn 1 (`triage`):** Inspect the SQLite schema (`orders`, `order_items`, `refunds`), reproduce the naive `JOIN` fan-out with `EXPLAIN QUERY PLAN`, and diagnose why revenue is inflated.
- **Turn 2 (`patch_and_verify`):** Synthesize a pre-aggregated CTE patch, run it inside a read-only SQLite sandbox, and verify net revenue against independent ground truth (**`$1,075.00`** across 3 regions).
- **Turn 3 (`audit_signoff`):** Emit a concise incident post-mortem with the unified SQL diff, query plan, and canonical **SHA-256** audit hash.

**Target audience:** Engineers shipping multi-turn tool-calling agents who care about silent correctness bugs, hidden retry loops, and runaway token bills — not just exception stack traces.

**Stack & Model Tiers:**
- **SDK & validation:** `sentry-sdk==3.1.0` (verified directly against the installed v3 API), `pydantic==2.14.4`, `python-dotenv==1.2.4`, `pytest==9.2.0`, stdlib `sqlite3`
- **Providers:** Deterministic zero-cost `--provider replay` (default, `$0.00` actual API spend) plus zero-bloat stdlib REST adapters for `--provider gemini`, `openai`, `groq`, and `ollama`
- **Model-tier benchmark labels:** Flagship tier (`gpt-4o`, estimated `$2.50 / $10.00` per 1M input/output tokens) vs. lightweight tier (`gpt-4o-mini`, estimated `$0.15 / $0.60` per 1M input/output tokens)

---

## Demo

- **Interactive Live Demo (`AegisMesh`, zero setup / zero API key):** [https://devc-here.github.io/aegismesh/](https://devc-here.github.io/aegismesh/)
- **Walkthrough Video (`AegisMesh`):** [https://youtu.be/4EKPwiW0f7k](https://youtu.be/4EKPwiW0f7k)

*(The companion CLI streams both the `buggy` and `fixed` 3-turn agent runs directly into Sentry as OpenTelemetry `gen_ai.*` spans and writes a full JSON comparison report locally.)*

---

## Code

- **Sentry Tracing Companion Repo (`aegismesh-sentry-trace`):** [https://github.com/devC-here/aegismesh-sentry-trace](https://github.com/devC-here/aegismesh-sentry-trace)
- **Parent Multi-Agent Runtime (`AegisMesh`):** [https://github.com/devC-here/aegismesh](https://github.com/devC-here/aegismesh)

Reproduce both traces and the exact JSON report locally in one command:

```powershell
Copy-Item .env.example .env
# Add your SENTRY_DSN (omit it to run offline and emit trace_report.json only)
.venv\Scripts\python -m aegismesh_sentry.cli run --mode both --provider replay --out trace_report.json
```

All automated assertions pass via a real in-memory `sentry_sdk.transport.Transport` capturing serialized v2 span envelopes (no SDK mocking):

```text
OPENBLAS_NUM_THREADS=1 .venv\Scripts\pytest.exe -v
5 passed in 2.06s
```

---

## How I Traced My Agent with Sentry

Before writing a single wrapper, I introspected the installed **`sentry-sdk==3.1.0`** package — and caught **four real v3 breaking changes** that break copy-pasted v2 snippets:

1. `sentry_sdk.start_transaction()` and the `op=` kwarg are **removed** in v3. Spans use `sentry_sdk.start_span(name=..., attributes=...)` with `"sentry.op": OP.GEN_AI_*` and `"gen_ai.operation.name"` inside `attributes`.
2. Top-level `sentry_sdk.set_conversation_id()` is **absent** in v3.1.0. Conversation stitching lives on `sentry_sdk.ai.utils.set_conversation_id` and `scope.remove_conversation_id()`.
3. `send_default_pii` was replaced by `data_collection={"gen_ai": {"inputs": True, "outputs": True}}`.
4. `span.status` strictly accepts `"ok"` or `"error"` — richer OTel detail (`"internal_error"`) is recorded via `"sentry.status_detail"` and `"otel.status_code"`.

Here is the actual initialization and span hierarchy from `src/aegismesh_sentry/tracing.py`:

```python
import sentry_sdk
from sentry_sdk.ai.utils import set_conversation_id as _ai_set_conversation_id
from sentry_sdk.consts import OP, SPANDATA

sentry_sdk.init(
    dsn=resolved_dsn,
    environment=env,
    release="aegismesh-sentry-trace@0.1.0",
    traces_sample_rate=1.0,
    auto_session_tracking=False,
    data_collection={
        "gen_ai": {"inputs": io_enabled, "outputs": io_enabled},
    },
)

@contextmanager
def conversation_scope(conversation_id: str) -> Iterator[None]:
    """Attach `gen_ai.conversation.id` across turns and always clean it up."""
    scope = sentry_sdk.get_current_scope()
    _ai_set_conversation_id(conversation_id)
    try:
        yield
    finally:
        scope.remove_conversation_id()
```

Every turn wraps one root `gen_ai.invoke_agent` segment span around its child `gen_ai.chat` and `gen_ai.execute_tool` spans:

```python
# Root turn span
attrs = {
    "sentry.op": OP.GEN_AI_INVOKE_AGENT,
    SPANDATA.GEN_AI_OPERATION_NAME: "invoke_agent",
    SPANDATA.GEN_AI_AGENT_NAME: "aegismesh-sql-fanout-debugger",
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
    name=f"invoke_agent aegismesh-sql-fanout-debugger [{mode}:{turn_name}]",
    attributes=attrs,
) as span:
    yield span
```

- **Model calls (`gen_ai.chat`):** capture `gen_ai.request.model`, `gen_ai.response.model`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens`, `gen_ai.usage.total_tokens`, `gen_ai.request.messages`, `gen_ai.response.text`, `gen_ai.response.finish_reasons`, plus `aegismesh.estimated_usd` and `aegismesh.pricing_basis`.
- **Tool calls (`gen_ai.execute_tool`):** capture `gen_ai.tool.name`, `gen_ai.tool.type`, `gen_ai.tool.input`, `gen_ai.tool.output`, `aegismesh.tool.ok`, `aegismesh.tool.silent_swallowed`, and `aegismesh.tool.cached`.
- **Explicit failure marking (`set_span_error`):** sets `span.status = "error"`, `otel.status_code = "ERROR"`, `sentry.status_detail = "internal_error"`, `error.type`, and `error.message` (when not intentionally masked by the buggy mode).

---

## What the Traces Showed

> **Transparency note on numbers & pricing:** Every metric below is copied verbatim from `trace_report.json` generated with `--mode both --provider replay --out trace_report.json` on `sentry-sdk==3.1.0`. Replay mode makes **zero paid API calls** (`actual_api_spend_usd = 0.0`). All USD figures are deterministic `published_tier_estimate_usd_per_1m_tokens_not_actual_spend` estimates (`gpt-4o`: `$2.50` input / `$10.00` output per 1M tokens; `gpt-4o-mini`: `$0.15` input / `$0.60` output per 1M tokens) so model-tier routing and token bloat are directly comparable without pretending replay traffic hit a billing invoice.

### Performance Metrics: Before (`buggy`) vs. After (`fixed`)

| Metric | `buggy` Run | `fixed` Run | Exact Delta |
| :--- | ---: | ---: | ---: |
| Conversation ID | `aegismesh-buggy-3af328b52f62` | `aegismesh-fixed-ce59f3b62128` | Isolated 3-turn threads |
| Turns | `3` | `3` | — |
| Total latency (`ms`, local replay) | `21.949` | `6.888` | **`-68.62%`** |
| LLM calls (`gen_ai.chat`) | `5` | `3` | `-2` retries |
| Tool calls (`gen_ai.execute_tool`) | `7` | `3` | **`4` saved** |
| Schema lookups (`inspect_schema`) | `3` | `1` | **`2` duplicates eliminated** |
| Schema cache hits | `0` | `2` | `+2` reused |
| Broken tool retry loops | `2` | `0` | **`2` eliminated** |
| Silent errors masked `status="ok"` | `2` | `0` | **`2` eliminated** |
| Strict error spans (`status="error"`) | `0` | `0` | Clean run (enforced on SQL fail) |
| Input tokens | `5,914` | `762` | `-5,152` |
| Output tokens | `300` | `188` | `-112` |
| **Total tokens** | **`6,214`** | **`950`** | **`-84.71%` (`6.54x` bloat)** |
| **Estimated USD (tier pricing)** | **`$0.017786`** | **`$0.001347`** | **`-92.43%` (`13.2x` cheaper)** |
| Actual API spend USD (`replay`) | `$0.00` | `$0.00` | `$0` offline reproducibility |
| Reported total net revenue | `$2,110.00` | **`$1,075.00`** | **`$1,035.00` error fixed** |
| Ground-truth verification passed | `false` | **`true`** | Exact match across 3 regions |

### Per-Turn Trace Breakdown

| Mode | Turn | Tier / Model | LLM Calls | Tool Calls | Schema Lookup / Cache Hit | Broken Loops | Input / Output / Total Tokens | Est. USD | Latency (`ms`) |
| :--- | :--- | :--- | ---: | ---: | :---: | ---: | :---: | ---: | ---: |
| `buggy` | 1. `triage` | `flagship:gpt-4o` | `3` | `4` | `1` / `0` | `2` | `2,441 / 152 / 2,593` | `$0.007623` | `8.813` |
| `buggy` | 2. `patch_and_verify` | `flagship:gpt-4o` | `1` | `2` | `1` / `0` | `0` | `1,515 / 98 / 1,613` | `$0.004768` | `6.195` |
| `buggy` | 3. `audit_signoff` | `flagship:gpt-4o` | `1` | `1` | `1` / `0` | `0` | `1,958 / 50 / 2,008` | `$0.005395` | `4.134` |
| `fixed` | 1. `triage` | `lightweight:gpt-4o-mini` | `1` | `2` | `1` / `0` | `0` | `185 / 76 / 261` | `$0.000073` | `1.708` |
| `fixed` | 2. `patch_and_verify` | `flagship:gpt-4o` | `1` | `1` | `0` / `1` | `0` | `321 / 39 / 360` | `$0.001192` | `3.773` |
| `fixed` | 3. `audit_signoff` | `lightweight:gpt-4o-mini` | `1` | `0` | `0` / `1` | `0` | `256 / 73 / 329` | `$0.000082` | `0.925` |

### What Went Wrong: 4 Hidden Bugs Revealed Only by Traces

Without `gen_ai.*` span visibility, the `buggy` run finished cleanly with **every span green** (`span_status: "ok"` across all 3 turns) — while quietly delivering bad financials at `6.54x` the token cost and `13.2x` the estimated price:

1. **Silent `{"ok": false}` broken tool-call retry loops masked as `status="ok"`:** In Turn 1 (`triage`), the agent twice hallucinated non-existent columns (`SUM(net_rev)` and `SUM(o.net_revenue)` on `orders`). SQLite threw `OperationalError`, the tool wrapper caught the exception and returned `{"ok": false, "error": "..."}`, and the span still reported `status="ok"`. Result: `broken_tool_loops = 2`, `silent_error_spans_masked_ok = 2`, `strict_error_spans = 0` — completely invisible to crash-only alerting.
2. **Raw table-dump prompt bloat + retry amplification:** The `buggy` agent injected full CSV dumps (`dump_raw_tables_csv`) directly into prompt context and repeated them across retries. Turn 1 alone burned **`2,441` input tokens** (`2,593` total), and the 3-turn session hit **`6,214` tokens** vs. **`950`** after compaction (`6.54x` bloat).
3. **Duplicate uncached `inspect_schema` lookups across all 3 turns:** Because schema metadata wasn't cached across conversation state, `inspect_schema` executed once in Turn 1, again in Turn 2, and a third time in Turn 3 (`schema_lookups = 3`, `duplicate_schema_calls = 2`, `schema_cache_hits = 0`).
4. **Wrong model-tier routing:** Every turn — including trivial schema triage and final post-mortem formatting — defaulted to `flagship:gpt-4o`. Turn 3 alone spent `$0.005395` in estimated flagship tokens (`2,008` total tokens) just to format a summary, vs. **`$0.000082`** (`329` tokens) on `lightweight:gpt-4o-mini` — a **`65.8x`** single-turn cost disparity.

### How I Fixed It

1. **Strict Pydantic v2 tool schemas + honest span statuses:** Inputs validate against `InspectSchemaInput`, `ExecuteSqlInput`, and `VerifyRevenuePatchInput` (`extra="forbid"`), and failed tool calls in strict mode immediately call `set_span_error(...)` (`span.status = "error"`, `otel.status_code = "ERROR"`, `sentry.status_detail = "internal_error"`). Verified directly in `tests/test_tracing_and_agent.py`.
2. **Semantic context compaction:** Replaced raw CSV table dumps with `_compact_schema_summary()` (table name, row count, typed columns, foreign keys), cutting input tokens from **`5,914` → `762`** (`-87.12%`).
3. **Cross-turn schema cache:** Cached the Turn 1 `inspect_schema` output inside the conversation runner so Turns 2 and 3 hit cache (`schema_lookups`: `3 → 1`, `schema_cache_hits`: `0 → 2`, `duplicate_schema_calls`: `2 → 0`).
4. **Task-aware model-tier routing:** Routed `triage` and `audit_signoff` to `lightweight:gpt-4o-mini` and reserved `flagship:gpt-4o` strictly for `patch_and_verify` SQL synthesis — slashing estimated USD from **`$0.017786` → `$0.001347`** (`-92.43%`).
5. **Pre-aggregated CTE SQL fix verified against SQLite ground truth:** Order `101` has 2 items *and* 2 refunds (a 4× Cartesian fan-out on a naive `JOIN`), and Order `104` is `cancelled`. Pre-aggregating `item_totals` and `refund_totals` before joining fixes the inflation completely:

```sql
-- Fixed: pre-aggregate items & refunds separately, exclude cancelled orders
WITH item_totals AS (
    SELECT o.order_id, o.region, SUM(oi.qty * oi.unit_price) AS gross_amount
    FROM orders o
    JOIN order_items oi ON oi.order_id = o.order_id
    WHERE o.status != 'cancelled'
    GROUP BY o.order_id, o.region
),
refund_totals AS (
    SELECT r.order_id, SUM(r.amount) AS refund_amount
    FROM refunds r
    GROUP BY r.order_id
)
SELECT
    it.region,
    ROUND(SUM(it.gross_amount), 2) AS gross_revenue,
    ROUND(SUM(COALESCE(rt.refund_amount, 0.0)), 2) AS refund_total,
    ROUND(SUM(it.gross_amount) - SUM(COALESCE(rt.refund_amount, 0.0)), 2) AS net_revenue
FROM item_totals it
LEFT JOIN refund_totals rt ON rt.order_id = it.order_id
GROUP BY it.region
ORDER BY it.region;
```

#### Verified SQLite Revenue Output (`buggy` vs. `fixed`)

| Region | `buggy` Gross / Refund / Net | `fixed` Gross / Refund / Net | Error Removed |
| :--- | :---: | :---: | ---: |
| `ap-south` | `$1,150.00 / $150.00 / $1,000.00` | `$650.00 / $75.00 / $575.00` | `-$425.00` |
| `eu-west` | `$740.00 / $80.00 / $660.00` | `$240.00 / $40.00 / $200.00` | `-$460.00` |
| `us-east` | `$510.00 / $60.00 / $450.00` | `$330.00 / $30.00 / $300.00` | `-$150.00` |
| **Total Net** | **`$2,110.00`** *(unverified)* | **`$1,075.00`** *(exact match)* | **`-$1,035.00`** |

- **`buggy` Audit SHA-256:** `1fd049db9d766f7e90a2b3c7be61b3004d7ca52a4775fe3e9c732a944502ce52`
- **`fixed` Audit SHA-256:** `521b7629e2714f779174f2883281cea8bb11682d66e0dac58d024c75177e7591` *(11-step query plan starting with `2|0|0|CO-ROUTINE item_totals`, 38-line SQL diff)*

---

## Traces and Screenshots

> *Captured directly from Sentry after running `.venv\Scripts\python -m aegismesh_sentry.cli run --mode both --provider replay --out trace_report.json` against a free Sentry Python project (zero paid API spend; tier-estimated USD cost attribution).*

![Sentry Explore -> Agents dashboard showing $0.0191 total estimated cost across 6 agent runs and 10 tool calls for both aegismesh-buggy-3af328b52f62 and aegismesh-fixed-ce59f3b62128](https://raw.githubusercontent.com/devC-here/aegismesh-sentry-trace/main/docs/screenshots/01_sentry_ai_agents_dashboard.png)
*Sentry **Explore → Agents** overview showing `$0.0191` combined estimated cost (`gpt-4o`: `$0.019`, `gpt-4o-mini`: `$0.000156`), `6` agent runs, `10` tool calls (`run_sql_query`: `5`, `inspect_schema`: `4`, `verify_revenue_patch`: `1`), and both stitched conversations side by side (`$0.0178` vs `<$0.01`).*

![Sentry Explore -> Traces waterfall for trace ad5ee6a43d6d showing 24 spans, Issues 0, and silent ok:false SQL error output](https://raw.githubusercontent.com/devC-here/aegismesh-sentry-trace/main/docs/screenshots/02_sentry_buggy_waterfall.png)
*Sentry **Explore → Traces** waterfall (`ad5ee6a43d6d`, `24` spans, **`Issues 0`**) — expanding `execute_tool run_sql_query` exposes the silent masked failure `{"error": "no such column: net_rev", "ok": false}` that crash-only monitoring completely misses.*

![Sentry Explore -> Agents Conversation Timeline for aegismesh-fixed-ce59f3b62128 showing 950 tokens, model routing, and verified $1,075.00 net revenue](https://raw.githubusercontent.com/devC-here/aegismesh-sentry-trace/main/docs/screenshots/03_sentry_fixed_waterfall.png)
*Sentry **Explore → Agents → Conversations** Timeline for **`aegismesh-fixed-ce59f3b62128`** — `3` LLM calls, **`950` tokens**, `<$0.01` cost, model routing (`gpt-4o-mini` → `gpt-4o` → `gpt-4o-mini`), zero redundant `inspect_schema` calls, and `verify_revenue_patch` confirming `actual_total_net: 1075`, `expected_total_net: 1075`, `inflation_delta: 0`, `passed: true` with `EXPLAIN QUERY PLAN`.*

![Sentry Explore -> Agents Conversation Timeline for aegismesh-buggy-3af328b52f62 showing 6.2K tokens, 3x uncached inspect_schema calls, and RAW_DATABASE_CSV_EXPORT prompt bloat](https://raw.githubusercontent.com/devC-here/aegismesh-sentry-trace/main/docs/screenshots/04_sentry_conversations.png)
*Sentry **Explore → Agents → Conversations** Timeline for **`aegismesh-buggy-3af328b52f62`** — all `3` turns stitched via `gen_ai.conversation.id` (`5` LLM calls, **`6.2K` tokens**, **`$0.0178`** cost, `Errors 0`), clearly exposing `3×` uncached `1.27 kB` `inspect_schema` calls and `RAW_DATABASE_CSV_EXPORT` prompt bloat inside `chat gpt-4o`.*

---

## Bonus: Conversations, Broken Tool Calls & Wasted Tokens

### 1. Multi-Turn Conversations via `gen_ai.conversation.id`
Single-span debugging misses cross-turn waste like repeated `inspect_schema` calls. Using `sentry_sdk.ai.utils.set_conversation_id(conversation_id)` wrapped in `try / finally: scope.remove_conversation_id()`, Sentry stitches all 3 separate turn traces into one coherent thread in **Explore → Agents → Conversations** without leaking IDs across concurrent sessions:
- `aegismesh-buggy-3af328b52f62` (all 3 uncached, flagship-routed turns together)
- `aegismesh-fixed-ce59f3b62128` (all 3 cached, tier-routed turns ending with exact `$1,075.00` verification)

### 2. Catching Broken Tool Calls That Pretend to Succeed
Traditional exception alerts only trigger when an uncaught exception crashes a handler. Our `buggy` agent's SQL wrapper swallowed `OperationalError` into JSON (`{"ok": false, "error": "no such column: net_rev"}`) and returned `status="ok"` — leaving **`strict_error_spans = 0`** even while **`2` broken tool loops** burned extra LLM turns and led directly to an unverified `+$1,035.00` revenue error. Tagging `aegismesh.tool.ok` and `aegismesh.tool.silent_swallowed` alongside strict `span.status = "error"` (`sentry.status_detail = "internal_error"`) immediately separates real health from masked failure.

### 3. Anatomy of Wasted Tokens (`6,214` → `950`, **`6.54x`** Bloat)
- **Input tokens drove nearly all the waste:** Input tokens dropped **`87.12%`** (`5,914` → `762`), accounting for `5,152` of the `5,264` total tokens eliminated (`97.87%` of the waste) — raw table dumps repeated across retries dominated cost, not model prose (`300` vs. `188` output tokens).
- **Compounding effect with model-tier routing:** Removing bloat alone cuts tokens by `84.71%`; pairing compaction with `gpt-4o-mini` routing on `triage` and `audit_signoff` multiplies the savings into a **`92.43%` estimated cost reduction** (`13.2x` cheaper) while simultaneously fixing the `$1,035.00` SQL join fan-out error.

*Try the zero-setup browser cockpit of the parent runtime at [https://devc-here.github.io/aegismesh/](https://devc-here.github.io/aegismesh/) or run the companion CLI offline or with your own `SENTRY_DSN` via [https://github.com/devC-here/aegismesh-sentry-trace](https://github.com/devC-here/aegismesh-sentry-trace).*
