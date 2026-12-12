"""Official metric definitions shown on the dashboard.

Owner: finance-engineering. PROTECTED: changes need finance sign-off,
so the AI agent may only suggest changes to this file, never apply them.
"""
from collections_app.dashboard.queries import accounts_in_scope


def successful_collections(conn, month):
    row = conn.execute(
        "SELECT COALESCE(SUM(amount), 0) FROM payments "
        "WHERE substr(paid_at, 1, 7) = ? AND status = 'SUCCESS'",
        (month,),
    ).fetchone()
    return row[0]


def total_due(conn, month):
    """EMI due for the month across accounts that are still collectable."""
    rows = accounts_in_scope(conn)
    return sum(r["emi_due"] for r in rows if r["status"] != "CLOSED")


def recovery_rate(conn, month):
    due = total_due(conn, month)
    return round(successful_collections(conn, month) / due, 4) if due else 0.0
