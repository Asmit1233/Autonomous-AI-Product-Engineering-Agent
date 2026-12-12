"""HTTP API and static UI.

Run:  uvicorn app.main:app --reload     then open http://localhost:8000
The acting user is sent in the X-User header (the UI has a user picker; this is a demo, not real auth).
"""
import os

from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from app import audit, db, knowledge, llm, rbac
from app.agent import followups, orchestrator, tools

app = FastAPI(title="AI Product & Engineering Agent (MVP)")
STATIC = os.path.join(os.path.dirname(__file__), "static")
app.mount("/static", StaticFiles(directory=STATIC), name="static")
FAULTS = ["llm_down", "logs_unavailable", "test_infra_flaky"]


@app.on_event("startup")
def startup():
    db.init_db()
    with db.connect() as conn:
        conn.executemany("INSERT OR IGNORE INTO users VALUES (?,?,?)", rbac.USERS)
    tools.ensure_sandbox()
    knowledge.seed()


class Text(BaseModel):
    text: str


class Decision(BaseModel):
    approve: bool
    comment: str = ""


class Override(BaseModel):
    label: str
    comment: str = ""


class Resolve(BaseModel):
    keep_requirement_id: int
    rationale: str


class TicketUpdate(BaseModel):
    status: str


class Fault(BaseModel):
    name: str
    enabled: bool


def current(x_user):
    return rbac.get_user(x_user or "")


@app.get("/")
def index():
    return FileResponse(os.path.join(STATIC, "index.html"))


@app.get("/api/users")
def users():
    return db.fetch_all("SELECT * FROM users")


@app.get("/api/config")
def config():
    cfg = llm.config()
    return {"provider": cfg["provider"], "model_small": cfg.get("small"), "model_large": cfg.get("large"),
            "faults": {f: llm.fault_on(f) for f in FAULTS},
            "permissions": {r: sorted(p) for r, p in rbac.ROLE_PERMISSIONS.items()},
            "agent_permissions": sorted(rbac.AGENT_PERMISSIONS)}


@app.get("/api/issues")
def list_issues():
    return db.fetch_all("SELECT id, title, status, classification, confidence, requester_id, updated_at "
                        "FROM issues ORDER BY id DESC")


@app.post("/api/issues")
def create_issue(body: Text, x_user: str = Header(None)):
    user = current(x_user)
    rbac.require(user, "create_issue")
    return orchestrator.create_issue(user, body.text)


@app.get("/api/issues/{issue_id}")
def issue_detail(issue_id: int):
    issue = orchestrator.get_issue(issue_id)
    if not issue:
        raise HTTPException(404, "no such issue")
    q = lambda table, order="id": db.fetch_all(f"SELECT * FROM {table} WHERE issue_id=? ORDER BY {order}", (issue_id,))  # noqa: E731
    return {"issue": issue, "messages": q("messages"), "investigations": q("investigations"),
            "fix_attempts": q("fix_attempts"), "pull_requests": q("pull_requests"), "prds": q("prds", "version"),
            "requirements": q("requirements"), "conflicts": q("conflicts"), "approvals": q("approvals"),
            "tickets": q("tickets"), "followups": q("followups"), "audit": q("audit_log"),
            "tool_calls": q("tool_calls"), "llm_calls": q("llm_calls")}


@app.post("/api/issues/{issue_id}/messages")
def post_message(issue_id: int, body: Text, x_user: str = Header(None)):
    user = current(x_user)
    rbac.require(user, "message")
    return orchestrator.handle_message(issue_id, user, body.text)


@app.post("/api/issues/{issue_id}/inputs")
def stakeholder_input(issue_id: int, body: Text, x_user: str = Header(None)):
    user = current(x_user)
    rbac.require(user, "add_input")
    issue = orchestrator.get_issue(issue_id)
    if issue["classification"] not in ("feature", "enhancement"):
        raise HTTPException(400, "Stakeholder requirements apply to feature or enhancement requests.")
    db.insert("messages", issue_id=issue_id, author=user["id"], content=f"[requirement input] {body.text}", created_at=db.now())
    return orchestrator.add_stakeholder_input(issue_id, user, body.text)


@app.post("/api/issues/{issue_id}/classification")
def override_classification(issue_id: int, body: Override, x_user: str = Header(None)):
    """A human corrects the AI. The correction is stored and used for similar future requests."""
    user = current(x_user)
    rbac.require(user, "override_classification")
    issue = orchestrator.get_issue(issue_id)
    old = issue["classification"]
    orchestrator.set_classification(issue, body.label, f"Corrected by {user['name']}: {body.comment}", 1.0, actor=user["id"])
    knowledge.add("classification_correction", issue["description"][:80],
                  f"{issue['description']} -> {body.label} (was {old}). {body.comment}", tags=[body.label], source=user["id"])
    orchestrator.say(issue_id, f"{user['name']} corrected the classification from {old} to {body.label}. I'll use this "
                               "for similar requests. Re-planning.", kind="classification")
    issue = orchestrator.get_issue(issue_id)
    orchestrator.decide(issue, tools.manifest())
    return orchestrator.get_issue(issue_id)


@app.post("/api/approvals/{approval_id}/decision")
def decide_approval(approval_id: int, body: Decision, x_user: str = Header(None)):
    user = current(x_user)
    a = db.fetch_one("SELECT * FROM approvals WHERE id=?", (approval_id,))
    if not a or a["status"] != "pending":
        raise HTTPException(404, "no pending approval with that id")
    permission = {"merge_pr": "approve_pr", "prd": "approve_prd", "config_change": "approve_config_change",
                  "conflict": "resolve_conflict"}[a["kind"]]
    rbac.require(user, permission)
    issue = orchestrator.get_issue(a["issue_id"])
    if a["kind"] == "conflict":
        raise HTTPException(400, "Use /api/conflicts/{id}/resolve to choose which requirement to keep.")
    if a["kind"] == "prd":
        return orchestrator.approve_prd(a["issue_id"], user, body.approve, body.comment)
    db.update("approvals", approval_id, status="approved" if body.approve else "rejected", decided_by=user["id"],
              comment=body.comment, decided_at=db.now())
    audit.log(a["issue_id"], user["id"], f"{a['kind']}_{'approved' if body.approve else 'rejected'}", {"comment": body.comment})
    if a["kind"] == "merge_pr":
        if body.approve:
            orchestrator.merge_pr(a["ref_id"], user)
        else:
            db.update("pull_requests", a["ref_id"], status="rejected", reviewer=user["id"], decided_at=db.now())
            knowledge.add("feedback", f"PR rejected on issue #{a['issue_id']}", body.comment, source=user["id"])
            db.insert("tickets", issue_id=a["issue_id"], title=f"PR #{a['ref_id']} rejected: needs engineer",
                      detail=body.comment, owner_role="engineer", status="todo", created_at=db.now(), updated_at=db.now())
            orchestrator.set_status(issue, "ESCALATED", "PR rejected")
            orchestrator.say(a["issue_id"], f"{user['name']} rejected PR #{a['ref_id']}: {body.comment}. Escalated to "
                                            "engineering with the investigation; the feedback is saved for future fixes.")
    elif a["kind"] == "config_change":
        if body.approve:
            db.insert("tickets", issue_id=a["issue_id"], title="Apply calling-window change approved by compliance",
                      detail=f"{a['summary']} Approved by {user['name']}: {body.comment}", owner_role="engineer",
                      status="todo", created_at=db.now(), updated_at=db.now())
            orchestrator.set_status(issue, "IN_DELIVERY", "config change approved")
            orchestrator.say(a["issue_id"], f"{user['name']} approved the change request ({body.comment}). An engineer "
                                            "ticket is created to apply it; I'll confirm with you once it's live.")
        else:
            orchestrator.set_status(issue, "CLOSED", "config change rejected")
            orchestrator.say(a["issue_id"], f"{user['name']} declined the change: {body.comment.rstrip('.')}. The calling window stays as is.")
    return orchestrator.get_issue(a["issue_id"])


@app.post("/api/conflicts/{conflict_id}/resolve")
def resolve_conflict(conflict_id: int, body: Resolve, x_user: str = Header(None)):
    user = current(x_user)
    rbac.require(user, "resolve_conflict")
    c = db.fetch_one("SELECT * FROM conflicts WHERE id=?", (conflict_id,))
    if not c or c["status"] != "open":
        raise HTTPException(404, "no open conflict with that id")
    if body.keep_requirement_id not in c["requirement_ids"]:
        raise HTTPException(400, "that requirement is not part of this conflict")
    return orchestrator.resolve_conflict(conflict_id, user, body.keep_requirement_id, body.rationale)


@app.post("/api/tickets/{ticket_id}")
def update_ticket(ticket_id: int, body: TicketUpdate, x_user: str = Header(None)):
    user = current(x_user)
    rbac.require(user, "update_ticket")
    if body.status not in ("todo", "in_progress", "blocked", "done"):
        raise HTTPException(400, "status must be todo, in_progress, blocked or done")
    db.update("tickets", ticket_id, status=body.status, updated_at=db.now())
    t = db.fetch_one("SELECT * FROM tickets WHERE id=?", (ticket_id,))
    audit.log(t["issue_id"], user["id"], "ticket_updated", {"ticket": ticket_id, "status": body.status})
    return followups.ticket_changed(ticket_id)


@app.post("/api/followups/run")
def run_followups():
    return {"actions": followups.run()}


@app.get("/api/knowledge")
def knowledge_list():
    return db.fetch_all("SELECT * FROM knowledge ORDER BY id DESC")


@app.get("/api/metrics")
def metrics():
    return audit.metrics()


@app.get("/api/sandbox/{endpoint}")
def sandbox_api(endpoint: str, month: str = "2026-12", time: str = "19:00"):
    """SANDBOX: view the simulated system the agent investigates."""
    params = {"time": time} if endpoint == "dialer_check" else {"month": month}
    return tools.call_api(None, endpoint, params)


@app.post("/api/admin/faults")
def set_fault(body: Fault, x_user: str = Header(None)):
    user = current(x_user)
    rbac.require(user, "manage_faults")
    if body.name not in FAULTS:
        raise HTTPException(400, f"fault must be one of {FAULTS}")
    with db.connect() as conn:
        conn.execute("INSERT OR REPLACE INTO faults VALUES (?,?)", (body.name, int(body.enabled)))
    audit.log(None, user["id"], "fault_set", body.model_dump())
    return config()


@app.post("/api/admin/reset")
def reset(x_user: str = Header(None)):
    user = current(x_user)
    rbac.require(user, "reset_demo")
    orchestrator.reset_demo()
    return {"ok": True}
