"""Simulated HTTP APIs of the sandbox (called through cli.py so each call is isolated)."""
from collections_app.dashboard import metric_definitions, queries
from collections_app.db import connect
from collections_app.dialer import policy


def dashboard(month):
    conn = connect()
    return {
        "month": month,
        "total_collected": queries.total_collected(conn, month),
        "recovery_rate": metric_definitions.recovery_rate(conn, month),
        "agent_wise": queries.agent_wise_collected(conn, month),
        "portfolio": queries.portfolio_summary(conn),
    }


def finance_ledger(month):
    """Finance's reconciled ledger total (source of truth for money received)."""
    conn = connect()
    row = conn.execute(
        "SELECT COALESCE(SUM(amount),0) FROM ledger_entries WHERE substr(posted_at,1,7)=?", (month,)
    ).fetchone()
    return {"month": month, "ledger_total": round(row[0], 2)}


def finance_mis(month):
    conn = connect()
    row = conn.execute("SELECT recovery_rate, definition FROM finance_mis WHERE month=?", (month,)).fetchone()
    return {"month": month, "recovery_rate": row["recovery_rate"], "definition": row["definition"]} if row else {}


def dialer_check(time):
    allowed, reason = policy.can_call(time)
    return {"time": time, "allowed": allowed, "reason": reason}


ENDPOINTS = {"dashboard": dashboard, "finance_ledger": finance_ledger,
             "finance_mis": finance_mis, "dialer_check": dialer_check}
