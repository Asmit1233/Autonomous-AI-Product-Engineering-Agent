"""Classify a request as bug, feature, enhancement, configuration or duplicate, with an explanation.

The classification is re-run whenever new facts or evidence arrive, and every change is kept in
the issue's classification history with its reason. Human corrections are stored in the knowledge
base and consulted first for similar future requests.
"""
import json
import re

from app import knowledge, llm

LABELS = ["bug", "feature", "enhancement", "configuration", "duplicate"]
DEFINITIONS = {
    "bug": "existing behaviour differs from intended behaviour",
    "feature": "a new capability that does not exist today",
    "enhancement": "a change or addition to an existing capability",
    "configuration": "behaviour is controlled by a setting, policy or operational process, not by broken code",
    "duplicate": "the same problem is already tracked in another issue",
}
BUG = r"not working|incorrect|wrong|error|broken|fail|not receiving|not matching|mismatch|slow|crash|not allowing|blocked|can'?t|cannot|unable|not showing|missing|stopped"
FEATURE = r"we need|need an?\b|would like|\bwant\b|\badd\b|\bnew\b|\bbuild\b|option to|ability to|\bimprove\b|\bai\b|automate|export|download"
CONFIG = r"setting|config|permission|access|limit|window|policy|enable|disable|after \d+ ?(pm|am)|before \d+ ?(pm|am)|timing|hours"


def rule_classify(text, facts, man):
    low = text.lower()
    signals = {"bug": re.findall(BUG, low), "feature": re.findall(FEATURE, low), "config": re.findall(CONFIG, low)}
    signals = {k: [m if isinstance(m, str) else m[0] for m in v] for k, v in signals.items()}

    # Learned corrections from humans take priority over generic rules.
    corrections = knowledge.search(text, kinds=["classification_correction"], limit=1, min_score=0.45)
    if corrections:
        c = corrections[0]
        label = c["tags"][0] if c["tags"] else "bug"
        return {"label": label, "confidence": 0.8, "alternatives": [],
                "reason": f"A human previously corrected a similar request ('{c['title']}') to {label}."}

    existing = knowledge.search(text, kinds=["product_doc"], limit=1, min_score=0.25)
    if signals["bug"] and not re.search(r"we need|would like|option to|ability to", low):
        alt = ["configuration"] if signals["config"] else []
        reason = f"The user describes existing behaviour that seems wrong ({', '.join(sorted(set(signals['bug']))[:3])})."
        if alt:
            reason += (" It mentions a time or rule limit, so it could also be a deliberate configuration or "
                       "compliance restriction; investigation will check.")
        return {"label": "bug", "confidence": 0.55 if alt else 0.7, "alternatives": alt, "reason": reason}
    if signals["feature"]:
        if existing and re.search(r"option to|ability to|\badd\b|download|export|filter|also", low):
            return {"label": "enhancement", "confidence": 0.7, "alternatives": ["feature"],
                    "reason": f"It asks to extend something that already exists: \"{existing[0]['body'][:90]}\"."}
        return {"label": "feature", "confidence": 0.65, "alternatives": ["enhancement"],
                "reason": "It asks for a capability that the product documentation does not describe today."}
    if signals["config"]:
        return {"label": "configuration", "confidence": 0.5, "alternatives": ["bug"],
                "reason": "It is about a setting, permission or time window rather than broken behaviour."}
    return {"label": "bug", "confidence": 0.4, "alternatives": ["feature"],
            "reason": "Not enough signal yet; treating it as a possible bug until the user says more."}


def classify(issue, man, evidence_note=None):
    text = issue["description"] + " " + " ".join(str(v.get("value")) for v in issue["facts"].values())

    def fallback():
        return rule_classify(issue["description"], issue["facts"], man)

    def validate(out):
        if out.get("label") not in LABELS or out["label"] == "duplicate":
            raise ValueError("invalid label")  # duplicates are decided by the similarity check + user confirmation
        out["confidence"] = float(max(0.0, min(1.0, out.get("confidence", 0.5))))
        out.setdefault("alternatives", [])
        if not out.get("reason"):
            raise ValueError("missing reason")
        return out

    system = ("Classify an internal request for a product & engineering team. Labels: " + json.dumps(DEFINITIONS) +
              ". Be skeptical: a user saying 'fix this' does not make it a bug. Return JSON {label, confidence (0-1), "
              "reason (one or two sentences citing the user's words or the evidence), alternatives: [labels]}.")
    kb = [k["body"] for k in knowledge.search(text, limit=3)]
    user = json.dumps({"request": issue["description"], "facts": {k: v.get("value") for k, v in issue["facts"].items()},
                       "related_knowledge": kb, "evidence": evidence_note})
    out, meta = llm.run("classify", issue["id"], system, user, fallback, validate)
    return out, meta
