"""Data-access queries used by the collection dashboard.

Owner: dashboard team. The AI agent is allowed to propose changes here.
"""


def accounts_in_scope(conn):
    """All accounts tracked in the portfolio (used by several metrics)."""
    return conn.execute(
        "SELECT id, status, emi_due, settlement_amount FROM accounts"
    ).fetchall()


def total_collected(conn, month):
    """Total amount collected in a month (YYYY-MM), shown as the dashboard's headline number."""
    row = conn.execute(
        "SELECT COALESCE(SUM(amount), 0) FROM payments WHERE substr(paid_at, 1, 7) = ?",
        (month,),
    ).fetchone()
    return round(row[0], 2)


def portfolio_summary(conn):
    """Number of accounts per status. Written-off accounts stay in the portfolio for recovery tracking."""
    summary = {}
    for row in accounts_in_scope(conn):
        summary[row["status"]] = summary.get(row["status"], 0) + 1
    summary["TOTAL"] = sum(summary.values())
    return summary


def agent_wise_collected(conn, month):
    rows = conn.execute(
        "SELECT agent_id, SUM(amount) AS amt FROM payments "
        "WHERE substr(paid_at, 1, 7) = ? AND status = 'SUCCESS' GROUP BY agent_id ORDER BY agent_id",
        (month,),
    ).fetchall()
    return {r["agent_id"]: round(r["amt"], 2) for r in rows}
