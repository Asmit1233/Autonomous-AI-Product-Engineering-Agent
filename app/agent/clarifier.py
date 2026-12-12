"""Requirement gathering: work out what is known, what is missing, and what to ask next.

Not a questionnaire: the set of missing facts depends on the request type and on what the
user has already said, questions quote the user's own words and options the agent looked up
itself, and a fact is never asked about twice.
"""
import json
import re

from app import llm

MAX_ROUNDS = 3
DONT_KNOW = re.compile(r"\b(don'?t know|do not know|not sure|no idea|dunno|no clue|can'?t say)\b", re.I)

# slot -> (fallback regex over a sentence, description for the LLM)
SLOT_RULES = {
    "reference": (r"finance|ledger|bank|\bmis\b|statement|excel|sheet|expected|should be|compared|accounts team|reconcil",
                  "what the user compares the number against (the expected value or source of truth)"),
    "since_when": (r"\bsince\b|started|starting|yesterday|today|this (week|month)|last (week|month)|always|never (worked|been)|"
                   r"for (\d+|a few|two|three) (days|weeks)|\d{1,2}(st|nd|rd|th)\b|beginning of",
                   "when the problem started, or whether it ever worked"),
    "scope": (r"\b(all|every|everyone|everybody|only|some|few|specific|whole team|entire|nobody)\b",
              "who is affected (all users, a team, specific people)"),
    "error_message": (r"\bsays\b|error|popup|pop-up|displays|\bshows (an? )?(error|message|warning)|message (says|reads)",
                      "the exact error or message the user sees"),
    "affected_users": (r"\b(\d+|collection|calling|field|tele\w*|our|all|senior|new|junior)\s+(\w+\s+)?(agents|managers|users|staff|team|supervisors)\b",
                       "which users are affected and roughly how many"),
    "business_problem": (r"\bspend|\bspent|takes?\b|taking|waste|manual|slow|struggle|pain|problem|because|too much|too long|time on",
                         "the underlying business problem or pain today"),
    "solution_open": (r"not a must|not required|not necessary|open to|any solution|whatever works|does ?n[o']t have to be|just want|"
                      r"must be ai|has to be ai|ai is (a )?must|needs to be ai",
                      "whether the proposed solution (e.g. AI) is a hard requirement or the user is open to alternatives"),
    "baseline": (r"currently|\btoday\b|right now|at the moment|we (track|measure)|on average|\b(about|around) \d|measure",
                 "how the outcome is measured today and the current number"),
    "success_metric": (r"\bwant\b.*\d|target|goal|increase|reduce|\breach\b|within|by (the )?(end|q\d)|from \d+ to \d+",
                       "the target outcome that would make this a success, and by when"),
    "desired_change": (r"should|want|need|able to|option to|add|download|export",
                       "what exactly should change in the existing feature"),
}

MONTHS = {m: i for i, m in enumerate(["january", "february", "march", "april", "may", "june", "july", "august",
                                      "september", "october", "november", "december"], 1)}


def required_slots(issue_type, facts):
    """Which facts are needed before acting. Returns (required, optional)."""
    area = facts.get("area", {}).get("value")
    if issue_type in ("bug", "configuration"):
        if not area:
            return ["area"], ["since_when"]
        if area == "dashboard":
            return ["metric", "reference"], ["since_when"]
        if area == "dialer":
            return ["since_when", "error_message"], ["scope"]
        return ["since_when", "scope"], ["error_message"]
    if issue_type == "feature":
        req = ["business_problem", "affected_users"]
        if facts.get("solution_mentioned"):
            req.append("solution_open")
        return req + ["baseline", "success_metric"], []
    if issue_type == "enhancement":
        return ["desired_change", "affected_users", "business_problem"], ["success_metric"]
    return [], []


def missing_slots(issue_type, facts):
    required, optional = required_slots(issue_type, facts)
    return [s for s in required if s not in facts], [s for s in optional if s not in facts]


# ---------------- fact extraction ----------------

def _sentences(text):
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n", text) if s.strip()]


def rule_extract(text, last_asked, man):
    """Deterministic fallback: regex per slot over sentences, plus manifest lookups."""
    found = {}
    low = text.lower()
    # area: the manifest area whose keywords match most
    scores = {a: sum(1 for k in d["keywords"] if re.search(rf"\b{re.escape(k)}\b", low)) for a, d in man["areas"].items()}
    best = max(scores, key=scores.get)
    if scores[best]:
        found["area"] = best
    # metric: longest matching alias
    best_metric, best_len = None, 0
    for key, m in man["metrics"].items():
        for alias in m["aliases"]:
            if re.search(rf"(?<!\w){re.escape(alias)}(?!\w)", low) and len(alias) > best_len:
                best_metric, best_len = key, len(alias)
    if best_metric and (best_len > 5 or "metric" in last_asked):
        found["metric"] = best_metric
    t = re.search(r"\b(\d{1,2})(:\d{2})?\s?(pm|am)\b", low)
    if t:
        found["time_of_day"] = t.group(0)
    for name, num in MONTHS.items():
        if name in low or name[:3] + " " in low:
            found["month"] = f"2026-{num:02d}"
    if re.search(r"this month", low):
        found.setdefault("month", "2026-12")
    if re.search(r"\b(ai|artificial intelligence|machine learning|chatbot|ml)\b", low):
        found["solution_mentioned"] = "AI"
    for slot, (pattern, _) in SLOT_RULES.items():
        for sentence in _sentences(text):
            if re.search(pattern, sentence, re.I):
                found[slot] = sentence
                break
    # quoted error text is the best evidence of the message
    quoted = re.search(r"['\"“]([^'\"”]{4,})['\"”]", text)
    if quoted:
        found["error_message"] = quoted.group(1)
    return found


def extract(issue, text, last_asked, man, initial=False):
    """Returns (new_facts: slot->value, unknown_slots). Uses the LLM when available."""
    slot_desc = {s: d for s, (_, d) in SLOT_RULES.items()}
    slot_desc.update(area=f"one of {list(man['areas'])}", metric=f"one of {list(man['metrics'])}",
                     time_of_day="a time of day mentioned", month="YYYY-MM month mentioned",
                     solution_mentioned="a specific solution the user proposed, e.g. 'AI'")

    def fallback():
        facts = rule_extract(text, last_asked, man)
        if initial:  # the first message describes the problem; only take structural facts from it
            facts = {k: v for k, v in facts.items() if k in ("area", "metric", "time_of_day", "month",
                                                             "solution_mentioned", "error_message", "scope")}
        unknown = list(last_asked) if DONT_KNOW.search(text) else []
        # An answer that matched nothing is attributed to the first question we asked.
        if not initial and last_asked and not unknown and not any(s in facts for s in last_asked):
            facts[last_asked[0]] = text.strip()
        return {"facts": facts, "unknown": unknown}

    def validate(out):
        facts = {k: v for k, v in (out.get("facts") or {}).items() if k in slot_desc and v not in (None, "", [])}
        if "area" in facts and facts["area"] not in man["areas"]:
            facts.pop("area")
        if "metric" in facts and facts["metric"] not in man["metrics"]:
            facts.pop("metric")
        return {"facts": facts, "unknown": [s for s in out.get("unknown", []) if s in last_asked]}

    system = ("You extract facts from a user's message to an internal support agent. Only extract what the user "
              "actually said; never infer or invent. Return JSON {\"facts\": {slot: value}, \"unknown\": [slots the "
              "user said they do not know]}. Use short values in the user's words.")
    user = json.dumps({"slots": slot_desc, "already_known": {k: v.get("value") for k, v in issue["facts"].items()},
                       "questions_just_asked_about": last_asked, "is_first_message": initial, "message": text})
    out, meta = llm.run("extract_facts", issue["id"], system, user, fallback, validate)
    return out["facts"], out["unknown"], meta


# ---------------- question generation ----------------

def _template(slot, issue, man):
    facts = {k: v.get("value") for k, v in issue["facts"].items()}
    desc = issue["description"]
    vague = re.search(r"\b(incorrect|wrong|not matching|off|not working|slow|broken)\b", desc, re.I)
    metric = man["metrics"].get(facts.get("metric") or "", {})
    if slot == "area":
        return "Which part of the system is this about: the dashboard, the dialer, WhatsApp reminders, or reports?"
    if slot == "metric":
        options = ", ".join(m["label"] for m in man["metrics"].values())
        word = vague.group(1) if vague else "wrong"
        return (f"You said the numbers are {word}. The collection dashboard shows {options}. "
                f"Which of these looks {word}, and for which month?")
    if slot == "reference":
        refs = [m["reference"]["name"] for m in man["metrics"].values() if m.get("reference")]
        ref = (metric.get("reference") or {}).get("name") or " or the ".join(dict.fromkeys(refs))
        label = metric.get("label", "number")
        return (f"{'Incorrect' if vague else 'Different'} compared to what? For example, does the {label} not match the "
                f"{ref}, a bank statement, or a number you worked out yourself? If you have both numbers, please share them.")
    if slot == "since_when":
        if facts.get("area") == "dialer":
            when = facts.get("time_of_day", "that time")
            return (f"Did calls after {when} ever work, or have they always been blocked? That tells me whether "
                    f"something recently broke or whether this is a deliberate rule.")
        return "Since when have you noticed this? Did it look right before that?"
    if slot == "scope":
        return "Is this happening for everyone, or only for some agents or a particular team?"
    if slot == "error_message":
        return "What exactly do agents see on screen when this happens? The exact wording of the message helps."
    if slot == "affected_users":
        return "Which users do you mean: collection calling agents, field agents, supervisors, or someone else? Roughly how many?"
    if slot == "business_problem":
        return "What is getting in the way today? Where does their time go that you would like to win back?"
    if slot == "solution_open":
        sol = facts.get("solution_mentioned", "this specific solution")
        return (f"You asked for {sol} specifically. Is {sol} itself a requirement, or is the goal the outcome by "
                f"whatever works best? Sometimes a simpler change does more.")
    if slot == "baseline":
        return "How do you measure this today, and what is the current number?"
    if slot == "success_metric":
        return "What result would make this a success, and by when? A target for that number is ideal."
    if slot == "desired_change":
        return f"What exactly should change? I found this existing capability: {facts.get('existing_feature', 'none')}."
    return f"Could you tell me more about {slot.replace('_', ' ')}?"


def questions_for(issue, slots, man):
    def fallback():
        return {"questions": [{"slot": s, "text": _template(s, issue, man)} for s in slots]}

    def validate(out):
        qs = [q for q in out.get("questions", []) if q.get("slot") in slots and q.get("text")]
        if {q["slot"] for q in qs} != set(slots):
            raise ValueError("model did not cover exactly the missing slots")
        return {"questions": qs}

    system = ("You are a sharp product/engineering analyst gathering requirements. Write one short, specific "
              "question per missing slot. Refer to the user's own words, challenge vague or assumed statements, "
              "offer concrete options when useful, never ask about anything already known. "
              "Return JSON {\"questions\": [{\"slot\": ..., \"text\": ...}]}.")
    user = json.dumps({"request": issue["description"], "type": issue["classification"],
                       "known": {k: v.get("value") for k, v in issue["facts"].items()},
                       "missing_slots": {s: SLOT_RULES.get(s, ("", s))[1] for s in slots},
                       "dashboard_metrics": [m["label"] for m in man["metrics"].values()],
                       "draft_questions": fallback()["questions"]})
    out, meta = llm.run("ask_questions", issue["id"], system, user, fallback, validate)
    return out["questions"], meta


def plan_questions(issue, man):
    """Decide whether to ask more. Returns list of slots to ask now (empty = enough information)."""
    missing_req, missing_opt = missing_slots(issue["classification"], issue["facts"])
    asked = set(issue["asked"])
    missing_req = [s for s in missing_req if s not in asked]  # never ask the same thing twice
    missing_opt = [s for s in missing_opt if s not in asked]
    if not missing_req or issue["question_rounds"] >= MAX_ROUNDS:
        return []
    per_round = 3
    slots = missing_req[:per_round]
    if len(slots) < per_round and issue["question_rounds"] == 0:
        slots += missing_opt[: per_round - len(slots)]  # optional ones only ride along with the first round
    return slots


def looked_up_facts(issue, man):
    """Facts the agent can find itself instead of asking (avoids needless questions)."""
    found = {}
    if issue["classification"] == "enhancement" and "existing_feature" not in issue["facts"]:
        from app import knowledge
        hits = knowledge.search(issue["description"], kinds=["product_doc"], limit=1, min_score=0.2)
        if hits:
            found["existing_feature"] = hits[0]["body"]
    if issue["facts"].get("area", {}).get("value") == "dashboard" and "month" not in issue["facts"]:
        found["month"] = man["month_default"]  # default to the current month; stated in the summary
    return found

