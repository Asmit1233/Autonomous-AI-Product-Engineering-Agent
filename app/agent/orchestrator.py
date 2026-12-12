"""The workflow brain. Each incoming event (message, approval, input) updates persisted state, and
`decide()` picks the next action from that state. There is no fixed script: classification can
change mid-way, investigation evidence can re-route a bug to configuration, and a failed fix can
turn into an escalation.

State lives in the database, so a restart resumes exactly where an issue was.
"""
import os
import re
import shutil

from app import audit, db, knowledge
from app.agent import clarifier, classifier, investigator, product, resolver, tools

YES = re.compile(r"\b(yes|yeah|yep|correct|same|right|confirm(ed)?|it works|fixed|looks good|resolved|ok|okay|thanks|thank you|understood|fine)\b", re.I)
NO = re.compile(r"\b(no|nope|not|different|still|wrong|isn'?t|doesn'?t|didn'?t|broken)\b", re.I)
WANTS_CHANGE = re.compile(r"\b(change|extend|allow|need|want|exception|still|but|later|increase)\b", re.I)


# ---------------- helpers ----------------

def get_issue(issue_id):
    return db.fetch_one("SELECT * FROM issues WHERE id = ?", (issue_id,))


def user_name(user_id):
    if user_id == "agent":
        return "the agent"
    u = db.fetch_one("SELECT name FROM users WHERE id = ?", (user_id,))
    return u["name"] if u else user_id


def say(issue_id, text, kind="chat"):
    db.insert("messages", issue_id=issue_id, author="agent", content=text, kind=kind, created_at=db.now())


def set_status(issue, status, why=""):
    if issue["status"] != status:
        db.update("issues", issue["id"], status=status, updated_at=db.now())
        audit.log(issue["id"], "agent", "status_changed", {"from": issue["status"], "to": status, "why": why})
        issue["status"] = status


def set_classification(issue, label, reason, confidence, actor="agent", evidence=None):
    old = issue["classification"]
    if old == label and actor == "agent":
        db.update("issues", issue["id"], classification_reason=reason, confidence=confidence)
        issue.update(classification_reason=reason, confidence=confidence)
        return False
    history = issue["classification_history"] + [{"label": label, "reason": reason, "confidence": confidence,
                                                  "by": actor, "at": db.now(), "evidence": evidence}]
    db.update("issues", issue["id"], classification=label, classification_reason=reason, confidence=confidence,
              classification_history=history, updated_at=db.now())
    action = "classified" if old is None else ("classification_overridden" if actor != "agent" else "reclassified")
    audit.log(issue["id"], actor, action, {"from": old, "to": label, "reason": reason})
    issue.update(classification=label, classification_reason=reason, confidence=confidence, classification_history=history)
    return old is not None


def merge_facts(issue, new_facts, unknown, by):
    facts = dict(issue["facts"])
    for k, v in new_facts.items():
        if k not in facts or facts[k].get("value") in (None, "unknown"):
            facts[k] = {"value": v, "source": "user", "by": user_name(by)}
    for k in unknown:
        facts.setdefault(k, {"value": "unknown", "source": "user said they don't know", "by": user_name(by)})
    db.update("issues", issue["id"], facts=facts)
    issue["facts"] = facts


# ---------------- entry points ----------------

def guarded(fn):
    """If the agent itself crashes, record it, tell the requester, and hand the issue to a human."""
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except Exception as exc:  # deliberate catch-all: the workflow must never silently die
            import traceback
            issue_id = args[0] if isinstance(args[0], int) else None
            if issue_id is None:
                last = db.fetch_one("SELECT id FROM issues ORDER BY id DESC LIMIT 1")
                issue_id = last and last["id"]
            audit.log(issue_id, "agent", "agent_error", {"error": str(exc), "trace": traceback.format_exc()[-1500:]})
            if issue_id:
                issue = get_issue(issue_id)
                db.insert("tickets", issue_id=issue_id, title=f"Agent error on #{issue_id}", detail=traceback.format_exc()[-1500:],
                          owner_role="engineer", status="todo", created_at=db.now(), updated_at=db.now())
                set_status(issue, "ESCALATED", "agent error")
                say(issue_id, "Something went wrong on my side while working on this. I've logged the error and "
                              "handed the request to an engineer so it isn't lost.", kind="escalation")
                return get_issue(issue_id)
            raise
    return wrapper


@guarded
def create_issue(user, text):
    title = text.strip().split("\n")[0][:80]
    issue_id = db.insert("issues", title=title, description=text.strip(), requester_id=user["id"], status="NEW",
                         created_at=db.now(), updated_at=db.now())
    audit.log(issue_id, user["id"], "issue_created", {"text": text})
    db.insert("messages", issue_id=issue_id, author=user["id"], content=text, created_at=db.now())
    issue = get_issue(issue_id)
    man = tools.manifest()
    facts, unknown, _ = clarifier.extract(issue, text, [], man, initial=True)
    merge_facts(issue, facts, unknown, user["id"])
    result, meta = classifier.classify(issue, man)
    set_classification(issue, result["label"], result["reason"], result["confidence"])
    say(issue_id, f"I read this as a **{result['label']}** ({int(result['confidence'] * 100)}% sure). "
                  f"{result['reason']}" + (f" I'll keep {', '.join(result['alternatives'])} in mind."
                                           if result.get("alternatives") else ""), kind="classification")
    past = knowledge.search(text, kinds=["resolved_bug"], limit=1, min_score=0.3)
    if past:
        merge_facts(issue, {"similar_past_case": f"{past[0]['title']}: {past[0]['body']}"}, [], "agent")
        audit.log(issue_id, "agent", "past_case_found", {"knowledge_id": past[0]["id"], "score": past[0]["score"]})
        say(issue_id, f"This resembles a past case: \"{past[0]['title']}\". {past[0]['body']} "
                      "I'll check whether the same cause applies.", kind="note")
    dupes = knowledge.find_similar_issues(text, exclude_id=issue_id)
    if dupes:
        d = dupes[0]
        audit.log(issue_id, "agent", "duplicate_suspected", {"of": d["id"], "score": d["score"]})
        db.update("issues", issue_id, duplicate_of=d["id"])
        set_status(issue, "AWAITING_DUPLICATE_CONFIRMATION")
        say(issue_id, f"This looks like issue #{d['id']} \"{d['title']}\" (status: {d['status']}). "
                      f"Is it the same problem? If yes I'll link them so you get its updates.", kind="question")
        return get_issue(issue_id)
    decide(issue, man)
    return get_issue(issue_id)


@guarded
def handle_message(issue_id, user, text):
    issue = get_issue(issue_id)
    db.insert("messages", issue_id=issue_id, author=user["id"], content=text, created_at=db.now())
    audit.log(issue_id, user["id"], "message", {"text": text})
    man = tools.manifest()
    status = issue["status"]

    if status == "AWAITING_DUPLICATE_CONFIRMATION":
        if YES.search(text) and not NO.search(text):
            set_classification(issue, "duplicate", f"The requester confirmed it is the same as #{issue['duplicate_of']}.", 0.95)
            set_status(issue, "DUPLICATE")
            say(issue_id, f"Linked to #{issue['duplicate_of']}. You'll see its progress there.")
            say(issue["duplicate_of"], f"{user_name(user['id'])} reported the same problem in #{issue_id}.", kind="note")
            return get_issue(issue_id)
        db.update("issues", issue_id, duplicate_of=None)
        issue["duplicate_of"] = None
        say(issue_id, "Understood, I'll treat it as a separate problem.")
        set_status(issue, "CLARIFYING")
        if not YES.search(text) and not NO.search(text):
            pass  # their message may contain new facts; fall through to normal handling
        decide(issue, man)
        return get_issue(issue_id)

    if status == "INFORMED_WORKING_AS_INTENDED":
        if WANTS_CHANGE.search(text):
            return request_config_change(issue, user, text)
        set_status(issue, "CLOSED", "requester accepted the explanation")
        say(issue_id, "Closing this. Nothing was changed.")
        return get_issue(issue_id)

    if status == "AWAITING_REQUESTER_CONFIRMATION":
        return requester_confirmation(issue, user, text)

    if status in ("AWAITING_PR_APPROVAL", "AWAITING_PRD_APPROVAL", "AWAITING_CONFIG_APPROVAL", "AWAITING_DECISION",
                  "ESCALATED", "IN_DELIVERY"):
        pending = db.fetch_all("SELECT * FROM approvals WHERE issue_id=? AND status='pending'", (issue_id,))
        waiting = "; ".join(f"{a['summary']} (needs {a['requested_role'].replace('_', ' ')})" for a in pending)
        say(issue_id, f"Noted. Current status: {status.replace('_', ' ').lower()}."
                      + (f" Waiting on: {waiting}." if waiting else ""))
        if issue["classification"] in ("feature", "enhancement") and len(text.split()) > 4:
            say(issue_id, "If this changes a requirement, I've recorded it as stakeholder input.", kind="note")
            add_stakeholder_input(issue_id, user, text)
        return get_issue(issue_id)

    last_asked = issue["asked"][-3:] if issue["asked"] else []
    facts, unknown, _ = clarifier.extract(issue, text, last_asked, man)
    merge_facts(issue, facts, unknown, user["id"])
    if status in ("CANNOT_REPRODUCE", "REOPENED"):
        run_investigation(issue, man)
        return get_issue(issue_id)
    result, _ = classifier.classify(issue, man)
    if set_classification(issue, result["label"], result["reason"], result["confidence"]):
        say(issue_id, f"With what you've told me, I now read this as a **{result['label']}**. {result['reason']}",
            kind="classification")
    decide(issue, man)
    return get_issue(issue_id)


# ---------------- decision policy ----------------

def decide(issue, man):
    """Pick the next action from the current state."""
    for k, v in clarifier.looked_up_facts(issue, man).items():
        issue["facts"][k] = {"value": v, "source": "agent lookup", "by": "agent"}
    db.update("issues", issue["id"], facts=issue["facts"])

    slots = clarifier.plan_questions(issue, man)
    if slots:
        questions, _ = clarifier.questions_for(issue, slots, man)
        asked = issue["asked"] + [q["slot"] for q in questions]
        db.update("issues", issue["id"], asked=asked, question_rounds=issue["question_rounds"] + 1)
        issue.update(asked=asked, question_rounds=issue["question_rounds"] + 1)
        set_status(issue, "CLARIFYING", f"missing {slots}")
        audit.log(issue["id"], "agent", "asked_questions", {"slots": slots})
        say(issue["id"], "\n".join(f"{i}. {q['text']}" for i, q in enumerate(questions, 1)), kind="question")
        return

    required, optional = clarifier.required_slots(issue["classification"], issue["facts"])
    structural = ({"area", "metric", "month", "time_of_day"} if issue["classification"] in ("bug", "configuration")
                  else {"existing_feature", "solution_mentioned"})
    relevant = set(required + optional) | structural
    known = {k: v["value"] for k, v in issue["facts"].items() if v["value"] != "unknown" and k in relevant}
    unknown = [k for k, v in issue["facts"].items() if v["value"] == "unknown"]
    audit.log(issue["id"], "agent", "enough_information", {"known": known, "unknown": unknown})
    say(issue["id"], "Here's what I understand: " + "; ".join(f"{k.replace('_', ' ')}: {str(v).rstrip('.')}" for k, v in known.items())
        + (f". Still unknown (I won't assume these): {', '.join(unknown)}." if unknown else "."), kind="summary")

    if issue["classification"] in ("bug", "configuration"):
        run_investigation(issue, man)
    elif issue["classification"] in ("feature", "enhancement"):
        draft_prd(issue)


# ---------------- bug path ----------------

def run_investigation(issue, man):
    set_status(issue, "INVESTIGATING")
    say(issue["id"], "Investigating with the sandbox's logs, APIs, database (read-only) and source code.", kind="note")
    result = investigator.investigate(issue, man)
    db.insert("investigations", issue_id=issue["id"], evidence=result["evidence"], hypotheses=result["hypotheses"],
              root_cause=result.get("reason"), outcome=result["outcome"], created_at=db.now())
    audit.log(issue["id"], "agent", "investigated", {"outcome": result["outcome"], "tool_failures": result["tool_failures"]})
    evidence_lines = "\n".join(f"- {e['id']} ({e['source']}): {e['summary']}" for e in result["evidence"])
    say(issue["id"], f"Evidence collected:\n{evidence_lines}", kind="evidence")

    if result.get("suggested_classification") and result["suggested_classification"] != issue["classification"]:
        old = issue["classification"]
        set_classification(issue, result["suggested_classification"],
                           f"Investigation shows it is not broken code: {result['reason']}", 0.9, evidence=result["root_cause"]["evidence"])
        say(issue["id"], f"I'm changing the classification from **{old}** to **{issue['classification']}**: "
                         f"{result['reason']}", kind="classification")

    outcome = result["outcome"]
    if outcome == "fixable":
        say(issue["id"], f"Root cause ({int(result['root_cause']['confidence'] * 100)}% confidence): {result['summary']} "
                         "I'll try a fix in an isolated branch and run the tests.", kind="root_cause")
        res = resolver.resolve(issue, result, man)
        report_resolution(issue, res)
    elif outcome == "working_as_intended":
        set_status(issue, "INFORMED_WORKING_AS_INTENDED")
        say(issue["id"], f"{result['summary']} So there is nothing to fix in the code, and I won't change the setting: "
                         f"it is a compliance control that only the {result['change_requires_role'].replace('_', ' ')} can approve. "
                         "If the business needs calls after this time, tell me why and I'll raise a change request for that approval.",
            kind="resolution")
    elif outcome == "cannot_reproduce":
        set_status(issue, "CANNOT_REPRODUCE")
        say(issue["id"], f"I couldn't reproduce it: {result['reason']} Can you share a specific example "
                         "(month, number you saw, and number you expected)?", kind="question")
    else:
        res = resolver.escalate(issue, result, [], [], [], man)
        report_resolution(issue, res)


def report_resolution(issue, res):
    if res["outcome"] == "pr_opened":
        a = res["attempts"]
        retried = f" It took {len(a)} attempts; I learned: {' '.join(res['revisited'])}" if len(a) > 1 else ""
        set_status(issue, "AWAITING_PR_APPROVAL")
        say(issue["id"], f"Fix ready: all tests pass, including a new regression test built from the evidence.{retried} "
                         f"I opened PR #{res['pr_id']} for an engineer to review. Nothing changes in the live system "
                         "until an engineer approves and merges it.", kind="resolution")
        return
    set_status(issue, "ESCALATED")
    parts = [f"I couldn't safely resolve this myself, so I've escalated it to an engineer (ticket #{res['ticket_id']}) "
             "with the full investigation."]
    for a in res["attempts"]:
        parts.append(f"Attempt {a['attempt']} ({a['file']}) failed tests {a['failed_tests']}. "
                     + (a["analysis"]["text"] if a["analysis"] else ""))
    for s in res.get("suggestions", []):
        parts.append(f"The right place for the fix is {s['file']}, which is owned by {s['owner']}; I'm not allowed to "
                     "change it, so I attached the suggested patch to the ticket.")
    say(issue["id"], "\n".join(parts), kind="escalation")


def merge_pr(pr_id, user):
    pr = db.fetch_one("SELECT * FROM pull_requests WHERE id = ?", (pr_id,))
    issue = get_issue(pr["issue_id"])
    for relpath, content in pr["files"].items():
        full = os.path.join(tools.MAIN, relpath)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w") as f:
            f.write(content)
    db.update("pull_requests", pr_id, status="merged", reviewer=user["id"], decided_at=db.now())
    audit.log(issue["id"], user["id"], "pr_merged", {"pr": pr_id})
    # Verify against the original problem, not just the tests.
    man = tools.manifest()
    metric = issue["facts"].get("metric", {}).get("value")
    m = man["metrics"].get(metric or "")
    if m and m.get("reference"):
        month = issue["facts"].get("month", {}).get("value") or man["month_default"]
        shown = tools.call_api(issue["id"], m["dashboard"]["endpoint"], {"month": month})[m["dashboard"]["field"]]
        truth = tools.call_api(issue["id"], m["reference"]["endpoint"], {"month": month})[m["reference"]["field"]]
        ok = abs(shown - truth) < 1e-4
        audit.log(issue["id"], "agent", "post_merge_verification", {"dashboard": shown, "reference": truth, "ok": ok})
        if not ok:
            set_status(issue, "REOPENED", "post-merge verification failed")
            say(issue["id"], f"After the merge the dashboard shows {shown} but the {m['reference']['name']} says {truth}. "
                             "Reopening and investigating again.")
            return
        say(issue["id"], f"PR #{pr_id} merged by {user['name']}. I checked the live sandbox: the dashboard now shows "
                         f"{shown:,}, matching the {m['reference']['name']} ({truth:,}). "
                         f"{user_name(issue['requester_id'])}, can you confirm it looks right on your side?")
    set_status(issue, "AWAITING_REQUESTER_CONFIRMATION")


def requester_confirmation(issue, user, text):
    if NO.search(text) and not re.search(r"\bno (problem|issue)s?\b", text, re.I):
        set_status(issue, "REOPENED", "requester says it is not solved")
        audit.log(issue["id"], user["id"], "reopened", {"text": text})
        say(issue["id"], "Thanks for checking. Reopening and looking again with what you've told me.")
        merge_facts(issue, {"reopen_reason": text}, [], user["id"])
        if issue["classification"] in ("bug", "configuration"):
            run_investigation(issue, tools.manifest())
        return get_issue(issue["id"])
    set_status(issue, "CLOSED", "requester confirmed")
    inv = db.fetch_one("SELECT * FROM investigations WHERE issue_id=? ORDER BY id DESC LIMIT 1", (issue["id"],))
    if inv and inv["root_cause"]:
        knowledge.add("resolved_bug", issue["title"], f"{issue['description']} Root cause: {inv['root_cause']}",
                      source=f"issue #{issue['id']}")
    say(issue["id"], "Great, closing this. I've added the root cause to the knowledge base for similar reports.")
    return get_issue(issue["id"])


def request_config_change(issue, user, text):
    approval = db.insert("approvals", issue_id=issue["id"], kind="config_change", requested_role="compliance_officer",
                         status="pending", created_at=db.now(),
                         summary=f"Change request for the calling window from {user['name']}: \"{text}\"")
    db.insert("followups", issue_id=issue["id"], to_role="compliance_officer", status="open", created_at=db.now(),
              message=f"Please review change request #{approval} on the calling window.")
    set_status(issue, "AWAITING_CONFIG_APPROVAL")
    say(issue["id"], "I've raised a change request with the compliance officer, with your reason and the evidence. "
                     "I can't change the calling window myself; if compliance approves, an engineer makes the change.")
    return get_issue(issue["id"])


# ---------------- product path ----------------

def draft_prd(issue):
    prd, meta = product.generate_prd(issue, user_name(issue["requester_id"]))
    version = product.save_version(issue["id"], prd, "pending_approval", "First draft from requirement gathering", "agent")
    for r in prd["requirements"]:
        db.insert("requirements", issue_id=issue["id"], topic=r["topic"], stance=r["stance"],
                  statement=f"{r['id']}: {r['text']}", stakeholder_id="agent", status="proposed", created_at=db.now())
    db.insert("approvals", issue_id=issue["id"], kind="prd", ref_id=version, requested_role="product_owner",
              status="pending", summary=f"Approve PRD v{version}", created_at=db.now())
    set_status(issue, "AWAITING_PRD_APPROVAL")
    scope = "; ".join(s["text"] for s in prd["recommended_scope"][:3])
    say(issue["id"], f"I drafted PRD v{version}. Recommended scope: {scope} I've listed "
                     f"{len(prd['alternatives'])} alternatives (including ones without AI), "
                     f"{len(prd['assumptions'])} assumptions that still need validation and "
                     f"{len(prd['open_questions'])} open questions, each marked with where it came from. "
                     "The product owner needs to approve it before engineering tickets are created.", kind="prd")


def approve_prd(issue_id, user, approve, comment=""):
    issue = get_issue(issue_id)
    prd = product.latest(issue_id)
    with db.connect() as conn:
        conn.execute("UPDATE prds SET status=? WHERE id=?", ("approved" if approve else "changes_requested", prd["id"]))
        conn.execute("UPDATE approvals SET status=?, decided_by=?, comment=?, decided_at=? WHERE issue_id=? AND kind='prd' "
                     "AND status='pending'", ("approved" if approve else "rejected", user["id"], comment, db.now(), issue_id))
    audit.log(issue_id, user["id"], "prd_approved" if approve else "prd_changes_requested", {"version": prd["version"], "comment": comment})
    if not approve:
        set_status(issue, "CLARIFYING")
        say(issue_id, f"{user['name']} asked for changes to PRD v{prd['version']}: {comment}. I'll fold this in as stakeholder input.")
        add_stakeholder_input(issue_id, user, comment)
        return get_issue(issue_id)
    reqs = db.fetch_all("SELECT * FROM requirements WHERE issue_id=? AND status='proposed'", (issue_id,))
    existing_titles = {t["title"] for t in db.fetch_all("SELECT title FROM tickets WHERE issue_id=?", (issue_id,))}
    unconfirmed = [d["text"] for d in prd["content"].get("dependencies", []) if "assumption" in d.get("source", "")]
    for r in reqs:
        db.update("requirements", r["id"], status="agreed")
        title = r["statement"][:90]
        if title in existing_titles:
            continue
        # A ticket is blocked when it depends on something the PRD marks as unconfirmed.
        blocker = next((d for d in unconfirmed
                        if len(set(knowledge.tokens(d)) & set(knowledge.tokens(r["statement"]))) >= 2), None)
        db.insert("tickets", issue_id=issue_id, title=title, detail=r["statement"], owner_role="engineer",
                  status="blocked" if blocker else "todo", blocked_by=blocker,
                  created_at=db.now(), updated_at=db.now())
    set_status(issue, "IN_DELIVERY")
    say(issue_id, f"{user['name']} approved PRD v{prd['version']}. I created engineering tickets and will track them, "
                  "follow up on blockers, and check the success metric with you once they're done.")
    return get_issue(issue_id)


def add_stakeholder_input(issue_id, user, statement):
    issue = get_issue(issue_id)
    existing = db.fetch_all("SELECT * FROM requirements WHERE issue_id=? AND status IN ('agreed','proposed','conflicted')", (issue_id,))
    found = product.detect(issue_id, statement, existing)
    same = [r for r in existing if r["topic"] == found["topic"] and r["stance"] == found["stance"]]
    open_conflict = db.fetch_one("SELECT * FROM conflicts WHERE issue_id=? AND topic=? AND status='open'", (issue_id, found["topic"]))
    # Agreeing with something already on record is support, not a new conflict.
    if same:
        status = "supports"
    elif found["conflicts_with"]:
        status = "conflicted"
    else:
        status = "proposed"
    req_id = db.insert("requirements", issue_id=issue_id, topic=found["topic"], stance=found["stance"], statement=statement,
                       stakeholder_id=user["id"], status=status, created_at=db.now())
    audit.log(issue_id, user["id"], "stakeholder_input", {"requirement": req_id, "topic": found["topic"],
                                                          "stance": found["stance"], "conflicts_with": found["conflicts_with"]})
    prd = product.latest(issue_id)
    content = prd["content"] if prd else {k: [] for k in product.PRD_KEYS + ["conflicts", "decisions"]}

    if status == "conflicted" or (open_conflict and status == "supports"):
        if open_conflict:
            ids = open_conflict["requirement_ids"] + [req_id]
            db.update("conflicts", open_conflict["id"], requirement_ids=ids)
            conflict_id = open_conflict["id"]
        else:
            ids = found["conflicts_with"] + [req_id]
            conflict_id = db.insert("conflicts", issue_id=issue_id, topic=found["topic"], requirement_ids=ids,
                                    status="open", created_at=db.now())
            db.insert("approvals", issue_id=issue_id, kind="conflict", ref_id=conflict_id, requested_role="product_owner",
                      status="pending", created_at=db.now(),
                      summary=f"Decide conflicting requirements on '{found['topic']}' (conflict #{conflict_id})")
            db.insert("followups", issue_id=issue_id, to_role="product_owner", status="open", created_at=db.now(),
                      message=f"Conflict #{conflict_id} on '{found['topic']}' needs your decision.")
        positions = db.fetch_all(f"SELECT * FROM requirements WHERE id IN ({','.join('?' * len(ids))})", ids)
        content["conflicts"] = [c for c in content.get("conflicts", []) if c.get("id") != conflict_id] + [{
            "id": conflict_id, "topic": found["topic"], "status": "open, awaiting product owner decision",
            "positions": [{"requirement_id": p["id"], "by": user_name(p["stakeholder_id"]).replace("the agent", "PRD"), "stance": p["stance"],
                           "statement": p["statement"], "status": p["status"]} for p in positions]}]
        product.save_version(issue_id, content, prd["status"] if prd else "draft",
                             f"Recorded input from {user['name']}; conflict #{conflict_id} kept open, agreed text unchanged", "agent")
        if issue["status"] != "AWAITING_DECISION":
            db.update("issues", issue_id, owner_role=issue["status"])  # remember where to return after the decision
        set_status(issue, "AWAITING_DECISION")
        clash = "; ".join(f"#{p['id']} {user_name(p['stakeholder_id']).replace('the agent', 'PRD')}: \"{p['statement']}\" ({p['status']})" for p in positions)
        verb = ("supports one side of the open conflict" if status == "supports"
                else "conflicts with existing requirements")
        say(issue_id, f"{user['name']}'s input {verb} on '{found['topic']}'. I have not "
                      f"changed anything that was agreed. Positions on record: {clash}. The product owner needs to decide.",
            kind="conflict")
        return {"conflict_id": conflict_id, "requirement_id": req_id}

    if status == "supports":
        say(issue_id, f"{user['name']}'s input is consistent with the existing requirement on '{found['topic']}'; recorded as support.")
        return {"requirement_id": req_id}
    content.setdefault("requirements", []).append({"id": f"FR{len(content.get('requirements', [])) + 1}", "topic": found["topic"],
                                                   "stance": found["stance"], "text": statement,
                                                   "source": f"stated by {user['name']}", "status": "proposed"})
    version = product.save_version(issue_id, content, "pending_approval", f"Added requirement from {user['name']}", "agent")
    db.insert("approvals", issue_id=issue_id, kind="prd", ref_id=version, requested_role="product_owner", status="pending",
              summary=f"Approve PRD v{version} (new requirement from {user['name']})", created_at=db.now())
    say(issue_id, f"Added {user['name']}'s requirement to PRD v{version}; it needs product owner approval.")
    return {"requirement_id": req_id}


def resolve_conflict(conflict_id, user, keep_requirement_id, rationale):
    c = db.fetch_one("SELECT * FROM conflicts WHERE id=?", (conflict_id,))
    issue = get_issue(c["issue_id"])
    positions = db.fetch_all(f"SELECT * FROM requirements WHERE id IN ({','.join('?' * len(c['requirement_ids']))})",
                             c["requirement_ids"])
    kept = next(p for p in positions if p["id"] == keep_requirement_id)
    for p in positions:
        if p["id"] == kept["id"] or (p["stance"] == kept["stance"] and p["status"] == "agreed"):
            new_status = "agreed"
        elif p["stance"] == kept["stance"]:
            new_status = "supports"
        else:
            new_status = "rejected"
        db.update("requirements", p["id"], status=new_status, decision_id=conflict_id)
    db.update("conflicts", conflict_id, status="resolved", resolved_by=user["id"], resolved_at=db.now(),
              resolution=f"keep #{kept['id']} ({kept['stance']})", rationale=rationale)
    with db.connect() as conn:
        conn.execute("UPDATE approvals SET status='approved', decided_by=?, comment=?, decided_at=? "
                     "WHERE kind='conflict' AND ref_id=? AND status='pending'", (user["id"], rationale, db.now(), conflict_id))
        conn.execute("UPDATE followups SET status='done' WHERE issue_id=? AND to_role='product_owner' AND message LIKE ?",
                     (issue["id"], f"Conflict #{conflict_id}%"))
    audit.log(issue["id"], user["id"], "conflict_resolved", {"conflict": conflict_id, "kept": kept["id"], "rationale": rationale})
    prd = product.latest(issue["id"])
    content = prd["content"]
    for r in content.get("requirements", []):
        if r.get("topic") == c["topic"] and r.get("stance") != kept["stance"]:
            r["history"] = r.get("history", []) + [{"text": r["text"], "replaced_by_decision": conflict_id}]
            r["text"], r["stance"], r["source"] = kept["statement"], kept["stance"], f"decision #{conflict_id} by {user['name']}"
    content["conflicts"] = [dict(x, status=f"resolved: kept #{kept['id']}") if x.get("id") == conflict_id else x
                            for x in content.get("conflicts", [])]
    content.setdefault("decisions", []).append({"id": conflict_id, "topic": c["topic"], "decided_by": user["name"],
                                                "kept": kept["statement"], "rationale": rationale,
                                                "rejected": [p["statement"] for p in positions if p["stance"] != kept["stance"]]})
    version = product.save_version(issue["id"], content, prd["status"], f"Decision on conflict #{conflict_id}", user["id"])
    back = issue["owner_role"] if issue["owner_role"] and issue["owner_role"].isupper() else "IN_DELIVERY"
    set_status(issue, back, "conflict resolved")
    say(issue["id"], f"{user['name']} decided conflict #{conflict_id}: keep \"{kept['statement']}\" Reason: {rationale.rstrip('.')}. "
                     f"PRD v{version} records the decision and the rejected position.", kind="decision")
    return get_issue(issue["id"])


# ---------------- admin ----------------

def reset_demo():
    with db.connect() as conn:
        for t in ("issues", "messages", "audit_log", "tool_calls", "llm_calls", "llm_cache", "investigations",
                  "fix_attempts", "pull_requests", "prds", "requirements", "conflicts", "approvals", "tickets",
                  "followups", "knowledge", "faults"):
            conn.execute(f"DELETE FROM {t}")
        conn.execute("DELETE FROM sqlite_sequence")
    if os.path.exists(tools.MAIN):
        shutil.rmtree(tools.MAIN)
    tools.ensure_sandbox(reset=True)
    knowledge.seed()
