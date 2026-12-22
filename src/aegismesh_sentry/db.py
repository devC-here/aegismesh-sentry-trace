"""Real in-memory SQLite revenue-fanout fixture and read-only verifier."""

from __future__ import annotations

import csv
import difflib
import hashlib
import io
import json
import re
import sqlite3
import time
from typing import Any

from .models import RegionSummary, VerificationReport

EXPECTED_TOTAL_NET_USD = 1075.00

FORBIDDEN_SQL_PATTERN = re.compile(
    r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|REPLACE|TRUNCATE|ATTACH|DETACH|PRAGMA|VACUUM)\b",
    re.IGNORECASE,
)

SQL_FANOUT_BROKEN = """SELECT
    o.region,
    SUM(oi.qty * oi.unit_price) AS gross_revenue,
    SUM(r.amount) AS refund_total,
    SUM(oi.qty * oi.unit_price) - SUM(r.amount) AS net_revenue
FROM orders o
JOIN order_items oi ON oi.order_id = o.order_id
LEFT JOIN refunds r ON r.order_id = o.order_id
GROUP BY o.region
ORDER BY o.region;"""

SQL_FANOUT_REPAIRED = """WITH item_totals AS (
    SELECT
        o.order_id,
        o.region,
        SUM(oi.qty * oi.unit_price) AS gross_amount
    FROM orders o
    JOIN order_items oi ON oi.order_id = o.order_id
    WHERE o.status != 'cancelled'
    GROUP BY o.order_id, o.region
),
refund_totals AS (
    SELECT
        r.order_id,
        SUM(r.amount) AS refund_amount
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
ORDER BY it.region;"""

# Deliberately broken column hallucinations used in buggy-mode silent retry loop.
SQL_BROKEN_COLUMN_ATTEMPT_1 = (
    "SELECT region, SUM(net_rev) AS net_revenue FROM orders GROUP BY region ORDER BY region;"
)
SQL_BROKEN_COLUMN_ATTEMPT_2 = (
    "SELECT o.region, SUM(o.net_revenue) AS net_revenue FROM orders o GROUP BY o.region ORDER BY o.region;"
)


def build_revenue_db() -> sqlite3.Connection:
    """Create the real SQLite DB exhibiting many-to-many item*refund join fanout."""
    conn = sqlite3.connect(":memory:")
    conn.executescript(
        """
        CREATE TABLE orders (
            order_id INTEGER PRIMARY KEY,
            region TEXT NOT NULL,
            status TEXT NOT NULL,
            order_date TEXT NOT NULL
        );
        CREATE TABLE order_items (
            item_id INTEGER PRIMARY KEY,
            order_id INTEGER NOT NULL,
            sku TEXT NOT NULL,
            qty INTEGER NOT NULL,
            unit_price REAL NOT NULL,
            FOREIGN KEY(order_id) REFERENCES orders(order_id)
        );
        CREATE TABLE refunds (
            refund_id INTEGER PRIMARY KEY,
            order_id INTEGER NOT NULL,
            amount REAL NOT NULL,
            reason TEXT NOT NULL,
            FOREIGN KEY(order_id) REFERENCES orders(order_id)
        );

        INSERT INTO orders VALUES
            (101, 'us-east', 'completed', '2026-12-01'),
            (102, 'us-east', 'completed', '2026-12-02'),
            (103, 'eu-west', 'completed', '2026-12-02'),
            (104, 'eu-west', 'cancelled', '2026-12-03'),
            (105, 'ap-south', 'completed', '2026-12-04'),
            (106, 'ap-south', 'completed', '2026-12-05');

        -- Order 101 has 2 items AND 2 refunds -> 4x cartesian fanout on naive JOIN!
        INSERT INTO order_items VALUES
            (1, 101, 'PRO-PLAN', 1, 120.00),
            (2, 101, 'ADDON-LOG', 2, 30.00),
            (3, 102, 'TEAM-SEAT', 3, 50.00),
            (4, 103, 'PRO-PLAN', 2, 100.00),
            (5, 103, 'SUPPORT', 1, 40.00),
            (6, 104, 'PRO-PLAN', 1, 500.00),
            (7, 105, 'ENTERPRISE', 1, 400.00),
            (8, 105, 'AUDIT-PACK', 1, 100.00),
            (9, 106, 'TEAM-SEAT', 2, 75.00);

        INSERT INTO refunds VALUES
            (1, 101, 20.00, 'promo_adj'),
            (2, 101, 10.00, 'partial_credit'),
            (3, 103, 40.00, 'addon_return'),
            (4, 105, 50.00, 'sla_credit'),
            (5, 105, 25.00, 'tax_rounding');
        """
    )
    return conn


def _validate_read_only_sql(sql: str) -> str:
    cleaned = sql.strip()
    if not cleaned:
        raise ValueError("SQL query must not be empty.")
    stripped_comments = re.sub(r"--.*?$", "", cleaned, flags=re.MULTILINE)
    if FORBIDDEN_SQL_PATTERN.search(stripped_comments):
        raise ValueError("Only read-only SELECT/WITH queries are allowed.")
    # Disallow multi-statement injection.
    without_trailing_semi = stripped_comments.rstrip().rstrip(";")
    if ";" in without_trailing_semi:
        raise ValueError("Multiple SQL statements are forbidden.")
    first_token = without_trailing_semi.lstrip().split(None, 1)[0].upper()
    if first_token not in {"SELECT", "WITH"}:
        raise ValueError(f"Query must start with SELECT or WITH, got {first_token}.")
    return without_trailing_semi + ";"


def inspect_schema(
    conn: sqlite3.Connection,
    tables: list[str] | None = None,
) -> dict[str, Any]:
    """Return structured schema metadata for the SQLite database."""
    all_tables = [
        row[0]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ).fetchall()
    ]
    selected = [t for t in all_tables if tables is None or t in tables]
    result: dict[str, Any] = {}
    for table in selected:
        cols = [
            {
                "name": row[1],
                "type": row[2],
                "notnull": bool(row[3]),
                "pk": bool(row[5]),
            }
            for row in conn.execute(f"PRAGMA table_info({table})").fetchall()
        ]
        fks = [
            {"from": row[3], "to_table": row[2], "to_column": row[4]}
            for row in conn.execute(f"PRAGMA foreign_key_list({table})").fetchall()
        ]
        row_count = int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
        result[table] = {"columns": cols, "foreign_keys": fks, "row_count": row_count}
    return {"tables": result, "table_count": len(result)}


def dump_raw_tables_csv(conn: sqlite3.Connection) -> str:
    """Dump all table rows as raw CSV (used to reproduce real prompt-bloat anti-pattern)."""
    buf = io.StringIO()
    writer = csv.writer(buf)
    schema = inspect_schema(conn)
    for table in schema["tables"]:
        buf.write(f"### TABLE: {table}\n")
        cur = conn.execute(f"SELECT * FROM {table}")
        headers = [d[0] for d in cur.description or []]
        writer.writerow(headers)
        for row in cur.fetchall():
            writer.writerow(row)
        buf.write("\n")
    return buf.getvalue()


def run_read_query(
    conn: sqlite3.Connection,
    sql: str,
    explain: bool = True,
) -> tuple[list[dict[str, Any]], list[str], float]:
    """Execute a read-only SELECT/WITH query and optionally capture EXPLAIN QUERY PLAN."""
    safe_sql = _validate_read_only_sql(sql)
    t0 = time.perf_counter()
    plan: list[str] = []
    if explain:
        plan_rows = conn.execute(f"EXPLAIN QUERY PLAN {safe_sql}").fetchall()
        plan = [f"{r[0]}|{r[1]}|{r[2]}|{r[3]}" for r in plan_rows]
    cur = conn.execute(safe_sql)
    columns = [d[0] for d in cur.description or []]
    rows = [dict(zip(columns, raw)) for raw in cur.fetchall()]
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)
    return rows, plan, elapsed_ms


def ground_truth_revenue(
    conn: sqlite3.Connection,
) -> tuple[dict[str, RegionSummary], float]:
    """Compute ground-truth gross, refund, and net totals independently per base table."""
    gross_rows = conn.execute(
        """
        SELECT o.region, SUM(oi.qty * oi.unit_price)
        FROM orders o
        JOIN order_items oi ON oi.order_id = o.order_id
        WHERE o.status != 'cancelled'
        GROUP BY o.region
        """
    ).fetchall()
    refund_rows = conn.execute(
        """
        SELECT o.region, SUM(r.amount)
        FROM orders o
        JOIN refunds r ON r.order_id = o.order_id
        WHERE o.status != 'cancelled'
        GROUP BY o.region
        """
    ).fetchall()
    gross_map = {str(r): float(g or 0.0) for r, g in gross_rows}
    refund_map = {str(r): float(x or 0.0) for r, x in refund_rows}
    regions = sorted(set(gross_map) | set(refund_map))
    by_region: dict[str, RegionSummary] = {}
    total_net = 0.0
    for reg in regions:
        gross = round(gross_map.get(reg, 0.0), 2)
        refunds = round(refund_map.get(reg, 0.0), 2)
        net = round(gross - refunds, 2)
        by_region[reg] = RegionSummary(
            gross_revenue=gross,
            refund_total=refunds,
            net_revenue=net,
        )
        total_net += net
    return by_region, round(total_net, 2)


def rows_to_region_summary(rows: list[dict[str, Any]]) -> tuple[dict[str, RegionSummary], float]:
    """Parse region revenue rows into structured summaries and total net revenue."""
    by_region: dict[str, RegionSummary] = {}
    for row in rows:
        lowered = {k.lower(): v for k, v in row.items()}
        region = str(lowered.get("region", "")).strip()
        if not region:
            continue
        by_region[region] = RegionSummary(
            gross_revenue=round(float(lowered.get("gross_revenue", 0.0) or 0.0), 2),
            refund_total=round(float(lowered.get("refund_total", 0.0) or 0.0), 2),
            net_revenue=round(float(lowered.get("net_revenue", 0.0) or 0.0), 2),
        )
    total_net = round(sum(r.net_revenue for r in by_region.values()), 2)
    return by_region, total_net


def verify_revenue_sql(
    conn: sqlite3.Connection,
    sql: str,
    expected_total_net: float = EXPECTED_TOTAL_NET_USD,
) -> VerificationReport:
    """Verify candidate SQL against independent SQLite ground truth."""
    truth_regions, truth_total = ground_truth_revenue(conn)
    rows, plan, exec_ms = run_read_query(conn, sql, explain=True)
    actual_regions, actual_total = rows_to_region_summary(rows)
    delta = round(actual_total - truth_total, 2)
    passed = (
        actual_regions == truth_regions
        and abs(actual_total - truth_total) < 1e-6
        and abs(actual_total - expected_total_net) < 1e-6
    )
    summary = (
        f"PASS: verified exact net revenue ${actual_total:,.2f} across {len(actual_regions)} regions."
        if passed
        else f"FAIL: got ${actual_total:,.2f}, expected ${truth_total:,.2f} (delta {delta:+,.2f})."
    )
    return VerificationReport(
        passed=passed,
        expected_total_net=truth_total,
        actual_total_net=actual_total,
        inflation_delta=delta,
        expected_by_region=truth_regions,
        actual_by_region=actual_regions,
        query_plan=plan,
        execution_ms=exec_ms,
        summary=summary,
    )


def sql_unified_diff(before_sql: str, after_sql: str) -> str:
    """Compute a concise unified diff between buggy and repaired SQL."""
    lines = difflib.unified_diff(
        before_sql.strip().splitlines(),
        after_sql.strip().splitlines(),
        fromfile="sql/revenue_buggy.sql",
        tofile="sql/revenue_fixed.sql",
        lineterm="",
    )
    return "\n".join(lines)


def compute_audit_sha256(payload: dict[str, Any]) -> str:
    """Compute deterministic SHA-256 hash over canonical JSON audit payload."""
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()
