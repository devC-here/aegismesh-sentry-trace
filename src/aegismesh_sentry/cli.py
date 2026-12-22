"""Single-command CLI for running buggy vs fixed Sentry-traced agent conversations."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Sequence

from dotenv import load_dotenv

from .agent import compute_deltas, run_agent
from .models import ProviderName, TraceReport
from .providers import create_provider
from .tracing import flush_sentry, get_sdk_version, init_sentry


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="aegismesh-sentry",
        description="Run the 3-turn SQLite revenue-fanout SRE agent with Sentry AI tracing.",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    run_cmd = sub.add_parser("run", help="Execute agent mode(s) and emit trace report JSON.")
    run_cmd.add_argument(
        "--mode",
        choices=["buggy", "fixed", "both"],
        default="both",
        help="Run buggy, fixed, or both comparison conversations.",
    )
    run_cmd.add_argument(
        "--provider",
        choices=["replay", "gemini", "openai", "groq", "ollama"],
        default="replay",
        help="LLM provider backend (default: deterministic zero-cost replay).",
    )
    run_cmd.add_argument(
        "--out",
        default="trace_report.json",
        help="Output JSON report path.",
    )
    run_cmd.add_argument(
        "--flush-timeout",
        type=float,
        default=5.0,
        help="Sentry flush timeout in seconds when SENTRY_DSN is configured.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    load_dotenv()
    parser = _build_parser()
    args = parser.parse_args(argv)

    provider_name: ProviderName = args.provider
    provider = create_provider(provider_name)
    sentry_active = init_sentry()
    if not sentry_active:
        print(
            "[info] SENTRY_DSN is not set — running offline and writing local report only. "
            "Set SENTRY_DSN in .env to stream gen_ai.* traces to Sentry."
        )
    else:
        print(f"[info] Sentry SDK {get_sdk_version()} initialized; streaming gen_ai.* traces.")

    try:
        buggy = None
        fixed = None
        if args.mode in ("buggy", "both"):
            buggy = run_agent("buggy", provider)
        if args.mode in ("fixed", "both"):
            fixed = run_agent("fixed", provider)

        deltas = compute_deltas(buggy, fixed) if buggy and fixed else None
        report = TraceReport(
            provider=provider_name,
            sentry_dsn_configured=sentry_active,
            sentry_sdk_version=get_sdk_version(),
            buggy=buggy,
            fixed=fixed,
            deltas=deltas,
        )

        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(report.model_dump(), indent=2) + "\n", encoding="utf-8")

        print(f"[done] Wrote {out_path}")
        if buggy:
            print(
                f"  buggy: total_tokens={buggy.total_tokens}, tool_calls={buggy.total_tool_calls}, "
                f"dup_schema={buggy.duplicate_schema_calls}, broken_loops={buggy.broken_tool_loops}, "
                f"masked_ok={buggy.silent_error_spans_masked_ok}, est_usd=${buggy.estimated_usd:.6f}, "
                f"net_rev=${buggy.reported_total_net_usd:,.2f} (conv={buggy.conversation_id})"
            )
        if fixed:
            print(
                f"  fixed: total_tokens={fixed.total_tokens}, tool_calls={fixed.total_tool_calls}, "
                f"dup_schema={fixed.duplicate_schema_calls}, broken_loops={fixed.broken_tool_loops}, "
                f"cache_hits={fixed.schema_cache_hits}, est_usd=${fixed.estimated_usd:.6f}, "
                f"net_rev=${fixed.reported_total_net_usd:,.2f} (conv={fixed.conversation_id})"
            )
        if deltas:
            print(
                f"  delta: token_reduction={deltas.token_reduction_pct:.2f}% "
                f"({deltas.token_bloat_ratio_buggy_vs_fixed:.2f}x bloat), "
                f"cost_reduction={deltas.estimated_cost_reduction_pct:.2f}% "
                f"({deltas.estimated_cost_ratio_buggy_vs_fixed:.2f}x cheaper), "
                f"tool_calls_saved={deltas.tool_calls_saved}, "
                f"revenue_error_fixed=${deltas.revenue_error_fixed_usd:,.2f}"
            )
    finally:
        if sentry_active:
            flush_sentry(timeout=args.flush_timeout)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
