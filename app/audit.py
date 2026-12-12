"""Audit trail and observability: every decision, tool call and LLM call is recorded."""
import time
from contextlib import contextmanager

from app import db


def log(issue_id, actor, action, detail=None):
    db.insert("audit_log", issue_id=issue_id, actor=actor, action=action,
              detail=detail or {}, created_at=db.now())


@contextmanager
def timed_tool(issue_id, tool, args):
    """Wrap a tool call: records duration, success and a short result summary."""
    start = time.time()
    record = {"ok": True, "summary": ""}
    try:
        yield record
    except Exception as exc:  # recorded, then re-raised so the caller can recover
        record["ok"] = False
        record["summary"] = f"error: {exc}"
        raise
    finally:
        db.insert("tool_calls", issue_id=issue_id, tool=tool, args=args, ok=int(record["ok"]),
                  result_summary=str(record["summary"])[:500],
                  duration_ms=int((time.time() - start) * 1000), created_at=db.now())


def metrics():
    one = db.fetch_one
    llm = one("""SELECT COUNT(*) n, COALESCE(SUM(fallback_used),0) fallbacks, COALESCE(SUM(cached),0) cached,
                 COALESCE(SUM(1-ok),0) errors, COALESCE(AVG(latency_ms),0) avg_latency_ms,
                 COALESCE(SUM(cost_usd),0) cost_usd, COALESCE(SUM(input_tokens),0) input_tokens,
                 COALESCE(SUM(output_tokens),0) output_tokens FROM llm_calls""")
    tools = one("SELECT COUNT(*) n, COALESCE(SUM(1-ok),0) errors, COALESCE(AVG(duration_ms),0) avg_ms FROM tool_calls")
    counts = {r["action"]: r["n"] for r in db.fetch_all("SELECT action, COUNT(*) n FROM audit_log GROUP BY action")}
    attempts = one("SELECT COUNT(*) n, COALESCE(SUM(passed),0) passed FROM fix_attempts")
    return {
        "llm": llm, "tools": tools, "fix_attempts": attempts,
        "escalations": counts.get("escalated", 0),
        "reclassifications": counts.get("reclassified", 0),
        "human_corrections": counts.get("classification_overridden", 0),
        "permission_denials": counts.get("permission_denied", 0),
        "retries": counts.get("retry", 0),
        "issues_by_status": db.fetch_all("SELECT status, COUNT(*) n FROM issues GROUP BY status"),
    }
