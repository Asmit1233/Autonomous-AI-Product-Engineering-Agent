"""Product-manager mode: turn a vague request into a versioned PRD, and handle stakeholder conflicts.

Rules the code enforces (not just the prompt):
  * every PRD item carries a source: what the user stated, what the knowledge base says, or an
    agent proposal / assumption that still needs validation;
  * a new PRD version is written for every change; old versions are never edited;
  * agreed requirements are never overwritten: a contradicting input opens a conflict that only
    the product owner can decide, and both positions stay on record.
"""
import copy
import json
import re

from app import audit, db, knowledge, llm

PRD_KEYS = ["problem", "users", "goals_metrics", "current_capabilities", "alternatives", "recommended_scope",
            "requirements", "edge_cases", "acceptance_criteria", "dependencies", "risks", "assumptions",
            "open_questions"]

# Option catalogue used by the fallback: pain words -> candidate solution and the requirement it implies.
OPTIONS = [
    {"pain": r"read|history|context|look up|background", "option": "Pre-call account summary",
     "ai": True, "addresses": "time spent reading account history before each call",
     "req": ("pre_call_summary", "show_summary",
             "Before each call, show the agent a short summary of the account: amount due, recent payments, "
             "recent promises to pay and recent call outcomes, generated from existing records.")},
    {"pain": r"note|typing|writing|after the call|wrap", "option": "AI-drafted call notes",
     "ai": True, "addresses": "time spent typing notes after each call",
     "req": ("call_notes_review", "agent_review_required",
             "After each call, draft the call note automatically; the agent reviews and edits it, and it is saved "
             "only when the agent confirms (the note becomes part of the customer record).")},
    {"pain": r"dial|wait|idle|no answer|ringing", "option": "Dialer pacing (predictive dialing)",
     "ai": False, "addresses": "idle time between connected calls",
     "req": ("dialer_pacing", "enable", "Dial the next account automatically when the agent becomes free.")},
    {"pain": r"which customer|priorit|who to call|order", "option": "Prioritised call queue (rules first)",
     "ai": False, "addresses": "calling accounts in the wrong order",
     "req": ("call_queue_priority", "rules_based", "Order each agent's queue by amount due and promise-to-pay dates.")},
]


def _src(user_name, slot):
    return f"stated by {user_name} ({slot.replace('_', ' ')})"


def fallback_prd(issue, requester_name):
    f = {k: v for k, v in issue["facts"].items()}
    val = lambda k: f.get(k, {}).get("value")  # noqa: E731
    by = lambda k: f.get(k, {}).get("by", requester_name)  # noqa: E731
    stated = lambda k: {"text": val(k), "source": _src(by(k), k)} if val(k) and val(k) != "unknown" else None  # noqa: E731
    problem_text = " ".join(str(val(k) or "") for k in ("business_problem", "desired_change"))
    chosen = [o for o in OPTIONS if re.search(o["pain"], problem_text, re.I)]
    caps = knowledge.search(issue["description"] + " " + problem_text, kinds=["product_doc"], limit=3, min_score=0.1)

    prd = {k: [] for k in PRD_KEYS}
    prd["title"] = f"PRD: {issue['title']}"
    prd["problem"] = [x for x in [stated("business_problem"),
                                  {"text": f"Original request: \"{issue['description']}\"", "source": "requester's first message"}] if x]
    prd["users"] = [x for x in [stated("affected_users")] if x]
    prd["goals_metrics"] = [x for x in [
        {"text": f"Baseline: {val('baseline')}", "source": _src(by('baseline'), 'baseline')} if val("baseline") else None,
        {"text": f"Target: {val('success_metric')}", "source": _src(by('success_metric'), 'success metric')} if val("success_metric") else None,
        {"text": "Guardrail: no drop in promise-to-pay kept rate or rise in complaints", "source": "agent proposal, needs approval"},
    ] if x]
    prd["current_capabilities"] = [{"text": c["body"], "source": f"knowledge base ({c['source']})"} for c in caps]
    if val("solution_open"):
        prd["problem"].append({"text": f"On the proposed solution: {val('solution_open')}", "source": _src(by('solution_open'), 'solution')})
    for o in OPTIONS:
        prd["alternatives"].append({"text": f"{o['option']}{' (uses AI)' if o['ai'] else ' (no AI needed)'}: addresses {o['addresses']}.",
                                    "source": "agent proposal",
                                    "fit": "addresses a stated pain" if o in chosen else "no stated pain points here"})
    if not chosen:
        prd["recommended_scope"].append({"text": "Run a short discovery first: shadow 3-5 agents for a day to measure "
                                         "where time goes before choosing a solution.", "source": "agent proposal"})
        prd["open_questions"].append({"text": "Where exactly does agent time go today?", "source": "missing information"})
    for i, o in enumerate(chosen, 1):
        topic, stance, text = o["req"]
        prd["recommended_scope"].append({"text": f"{o['option']}, because it addresses {o['addresses']}, which the requester named.",
                                         "source": "agent proposal based on stated pain"})
        prd["requirements"].append({"id": f"FR{i}", "topic": topic, "stance": stance, "text": text,
                                    "source": "agent proposal, needs approval", "status": "proposed"})
    if chosen:
        prd["requirements"].append({"id": f"FR{len(chosen) + 1}", "topic": "measurement", "stance": "track_metric",
                                    "text": f"Measure the success metric per agent per day before and after launch "
                                            f"({val('baseline') or 'baseline to be confirmed'}).",
                                    "source": "derived from stated success metric", "status": "proposed"})
    prd["edge_cases"] = [{"text": t, "source": "agent proposal"} for t in [
        "Account with no previous calls or payments (summary must say so, not invent history).",
        "Customer disputes the debt or has a complaint open.",
        "Call drops in the first seconds; no note should be drafted from silence.",
        "Customer speaks a language the agent or model handles poorly.",
    ]]
    prd["acceptance_criteria"] = [{"text": f"{r['id']} done when: {r['text']}", "source": "from requirement"} for r in prd["requirements"]]
    if val("success_metric"):
        prd["acceptance_criteria"].append({"text": f"Success: {val('success_metric')}, measured on the dashboard.",
                                           "source": _src(by('success_metric'), 'success metric')})
    prd["dependencies"] = [{"text": "Access to account, payment and call history (exists in the collections system).",
                            "source": "knowledge base"},
                           {"text": "Call recordings or transcripts for drafting notes (not confirmed to exist).",
                            "source": "assumption, needs validation"}] if chosen else []
    prd["risks"] = [{"text": "Customer data sent to an AI provider needs a data-processing review.", "source": "agent proposal"},
                    {"text": "Recording-based features need customer consent for call recording.", "source": "agent proposal"}]
    prd["assumptions"] = [{"text": t, "status": "needs validation"} for t in [
        "Time saved on reading and note-taking turns into more calls, not longer breaks.",
        "Existing records are accurate enough to summarise."]]
    for slot in ("baseline", "success_metric", "affected_users"):
        if not val(slot) or val(slot) == "unknown":
            prd["open_questions"].append({"text": f"Unknown: {slot.replace('_', ' ')}", "source": "requester did not know"})
    prd["conflicts"], prd["decisions"] = [], []
    return prd


def validate_prd(out):
    for k in PRD_KEYS:
        if not isinstance(out.get(k), list):
            raise ValueError(f"missing section {k}")
    for item in [i for k in PRD_KEYS for i in out[k]]:
        if not isinstance(item, dict) or not item.get("text") or not (item.get("source") or item.get("status")):
            raise ValueError("every PRD item needs text and a source")
    for r in out["requirements"]:
        if not (r.get("id") and r.get("topic") and r.get("stance")):
            raise ValueError("requirements need id, topic and stance")
        r["status"] = "proposed"
    out.setdefault("title", "PRD")
    out["conflicts"], out["decisions"] = [], []
    return out


def generate_prd(issue, requester_name):
    def fallback():
        return fallback_prd(issue, requester_name)

    system = ("You are a senior product manager. Write an implementation-ready PRD as JSON with keys "
              f"{PRD_KEYS} (+ title). Each section is a list of objects {{text, source}}. source must be one of: "
              "'stated by <name> (<topic>)', 'knowledge base (...)', 'agent proposal', 'assumption, needs validation'. "
              "Never present an assumption as a fact. Challenge the proposed solution and include at least one "
              "non-AI alternative. requirements items also need id (FR1..), topic (snake_case), stance (snake_case).")
    user = json.dumps({"request": issue["description"], "requester": requester_name,
                       "facts": {k: v.get("value") for k, v in issue["facts"].items()},
                       "existing_capabilities": [c["body"] for c in knowledge.search(issue["description"], kinds=["product_doc"], limit=5, min_score=0.05)],
                       "example_structure": fallback_prd(issue, requester_name)})
    prd, meta = llm.run("write_prd", issue["id"], system, user, fallback, validate_prd, tier="large")
    return prd, meta


def save_version(issue_id, content, status, note, actor):
    last = db.fetch_one("SELECT MAX(version) v FROM prds WHERE issue_id = ?", (issue_id,))
    version = (last["v"] or 0) + 1
    content = copy.deepcopy(content)
    content["version"] = version
    db.insert("prds", issue_id=issue_id, version=version, content=content, status=status, change_note=note,
              created_by=actor, created_at=db.now())
    audit.log(issue_id, actor, "prd_version_saved", {"version": version, "note": note})
    return version


def latest(issue_id):
    return db.fetch_one("SELECT * FROM prds WHERE issue_id = ? ORDER BY version DESC LIMIT 1", (issue_id,))


# ---------------- stakeholder inputs and conflicts ----------------

TOPIC_LEXICON = {
    "call_notes_review": (r"\bnotes?\b", [("auto_save", r"automatic|auto-?sav|without (the )?(agent|review|anyone|checking)|no review|skip|directly"),
                                          ("agent_review_required", r"review|confirm|approve|check|edit")]),
    "pre_call_summary": (r"summary", [("full_history", r"full|all|entire|complete"),
                                      ("limited_history", r"last \d+|only|\d+ months")]),
    "call_queue_priority": (r"queue|priorit|order", [("rules_based", r"rule|amount|due"), ("ai_ranked", r"\bai\b|model|predict")]),
}


def rule_topic(statement):
    for topic, (pattern, stances) in TOPIC_LEXICON.items():
        if re.search(pattern, statement, re.I):
            for stance, sp in stances:
                if re.search(sp, statement, re.I):
                    return topic, stance
            return topic, "unspecified"
    words = [w for w in knowledge.tokens(statement) if len(w) > 3][:2]
    return "other_" + "_".join(words), "stated"


def detect(issue_id, statement, existing):
    """Return {topic, stance, conflicts_with: [requirement ids], reason}."""
    def fallback():
        topic, stance = rule_topic(statement)
        clash = [r["id"] for r in existing if r["topic"] == topic and r["stance"] != stance
                 and stance != "unspecified" and r["status"] in ("agreed", "proposed", "conflicted")]
        return {"topic": topic, "stance": stance, "conflicts_with": clash,
                "reason": f"Same topic ({topic}) but a different position ({stance})." if clash else ""}

    def validate(out):
        ids = {r["id"] for r in existing}
        out["conflicts_with"] = [i for i in out.get("conflicts_with", []) if i in ids]
        if not out.get("topic") or not out.get("stance"):
            raise ValueError("topic and stance required")
        return out

    system = ("Compare a new stakeholder statement with existing requirements. Return JSON {topic (reuse an existing "
              "topic if it is about the same thing), stance (snake_case), conflicts_with: [ids of requirements it "
              "contradicts], reason}. Only flag a real contradiction, not a refinement.")
    user = json.dumps({"statement": statement, "existing": [{k: r[k] for k in ("id", "topic", "stance", "statement", "status")} for r in existing]})
    out, _ = llm.run("detect_conflict", issue_id, system, user, fallback, validate)
    return out
