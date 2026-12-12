"""Ownership after hand-off: chase pending approvals, surface blockers, keep the requester informed,
and ask the requester to validate the outcome once delivery is done.

Run it from the UI ("Run follow-ups") or `POST /api/followups/run`; in production this would be a
scheduled job.
"""
from app import audit, db
from app.agent.orchestrator import get_issue, say, set_status, user_name


def _followup(issue_id, to, message):
    exists = db.fetch_one("SELECT id FROM followups WHERE issue_id=? AND to_role=? AND message=? AND status='open'",
                          (issue_id, to, message))
    if exists:
        return None
    fid = db.insert("followups", issue_id=issue_id, to_role=to, message=message, status="open", created_at=db.now())
    audit.log(issue_id, "agent", "followup_sent", {"to": to, "message": message})
    return fid


def run():
    actions = []
    for a in db.fetch_all("SELECT * FROM approvals WHERE status='pending'"):
        if _followup(a["issue_id"], a["requested_role"], f"Reminder: {a['summary']} is waiting for your decision."):
            actions.append(f"#{a['issue_id']}: reminded {a['requested_role']} about '{a['summary']}'")
    for t in db.fetch_all("SELECT * FROM tickets WHERE status='blocked'"):
        if _followup(t["issue_id"], "product_owner", f"Ticket #{t['id']} is blocked: {t['blocked_by']}. Who can unblock it?"):
            actions.append(f"#{t['issue_id']}: asked product owner to unblock ticket #{t['id']}")
    for issue in db.fetch_all("SELECT * FROM issues WHERE status IN ('IN_DELIVERY','ESCALATED')"):
        tickets = db.fetch_all("SELECT * FROM tickets WHERE issue_id=?", (issue["id"],))
        if tickets and all(t["status"] == "done" for t in tickets):
            set_status(issue, "AWAITING_REQUESTER_CONFIRMATION", "all tickets done")
            say(issue["id"], f"All {len(tickets)} tickets are done. {user_name(issue['requester_id'])}, does this solve the "
                             "original problem? If it doesn't, tell me what's still wrong and I'll reopen it.")
            actions.append(f"#{issue['id']}: delivery complete, asked requester to validate")
        elif tickets:
            counts = {}
            for t in tickets:
                counts[t["status"]] = counts.get(t["status"], 0) + 1
            text = "Progress update: " + ", ".join(f"{n} {s}" for s, n in sorted(counts.items())) + " tickets."
            last = db.fetch_one("SELECT content FROM messages WHERE issue_id=? AND author='agent' ORDER BY id DESC LIMIT 1",
                                (issue["id"],))
            if not last or last["content"] != text:
                say(issue["id"], text, kind="progress")
                actions.append(f"#{issue['id']}: sent progress update to requester")
    for issue in db.fetch_all("SELECT * FROM issues WHERE status='AWAITING_REQUESTER_CONFIRMATION'"):
        if _followup(issue["id"], issue["requester_id"], f"Please confirm whether issue #{issue['id']} is solved."):
            actions.append(f"#{issue['id']}: asked requester to confirm")
    return actions


def ticket_changed(ticket_id):
    t = db.fetch_one("SELECT * FROM tickets WHERE id=?", (ticket_id,))
    issue = get_issue(t["issue_id"])
    say(issue["id"], f"Ticket #{t['id']} is now {t['status']}.", kind="progress")
    return issue
