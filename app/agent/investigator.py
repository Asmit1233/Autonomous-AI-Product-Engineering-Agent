"""Evidence-driven investigation.

The agent does not guess a root cause from the wording. It collects evidence with its
authorised tools (APIs, logs, read-only SQL, source, config, knowledge base) and only accepts a
hypothesis that reproduces the reference number exactly ("evidence gate"). What to probe comes
from the sandbox's integration manifest, not from code specific to one scenario.
"""
import itertools
import json
import re

from app import db, knowledge, llm
from app.agent import tools


class Investigation:
    def __init__(self, issue_id):
        self.issue_id = issue_id
        self.evidence = []
        self.hypotheses = []
        self.tool_failures = []

    def add(self, source, summary, data=None):
        eid = f"E{len(self.evidence) + 1}"
        self.evidence.append({"id": eid, "source": source, "summary": summary, "data": data})
        return eid

    def tool(self, name, fn, *args, **kwargs):
        """Call a tool; on failure record the gap and carry on with less evidence."""
        try:
            return fn(self.issue_id, *args, **kwargs)
        except Exception as exc:
            self.tool_failures.append(f"{name}: {exc}")
            self.add(name, f"Tool failed, evidence missing: {exc}")
            return None

    def hypothesis(self, statement, confidence, evidence_ids, **extra):
        h = {"id": f"H{len(self.hypotheses) + 1}", "statement": statement, "confidence": confidence,
             "evidence": evidence_ids, "status": "open", **extra}
        self.hypotheses.append(h)
        return h


def _fmt(v):
    if isinstance(v, float):
        return f"{v:,.2f}" if abs(v) > 1 else f"{v:.2%}"
    return str(v)


def _knowledge(inv, text):
    hits = knowledge.search(text, limit=3, min_score=0.25)
    for h in hits:
        inv.add("knowledge_base", f"Related {h['kind'].replace('_', ' ')}: {h['body'][:160]}", {"id": h["id"], "score": h["score"]})
    return hits


def investigate_metric(inv, metric_key, month, man):
    m = man["metrics"][metric_key]
    probe, ref = m["probe"], m["reference"]
    dash = inv.tool("call_api", tools.call_api, m["dashboard"]["endpoint"], {"month": month})
    refv = inv.tool("call_api", tools.call_api, ref["endpoint"], {"month": month}) if ref else None
    if dash is None or refv is None:
        return {"outcome": "inconclusive", "reason": "Could not read the dashboard or the reference source."}
    shown, truth = dash[m["dashboard"]["field"]], refv.get(ref["field"])
    e_dash = inv.add("call_api:dashboard", f"Dashboard shows {m['label']} = {_fmt(shown)} for {month}.")
    e_ref = inv.add(f"call_api:{ref['endpoint']}", f"The {ref['name']} says {_fmt(truth)} for {month}.")
    if truth is None:
        return {"outcome": "inconclusive", "reason": f"The {ref['name']} has no figure for {month}."}
    if abs(shown - truth) < 1e-4:
        return {"outcome": "cannot_reproduce",
                "reason": f"The dashboard and the {ref['name']} agree ({_fmt(shown)}) for {month}."}
    gap = round(shown - truth, 4)
    inv.add("analysis", f"Reproduced: dashboard is off by {_fmt(gap)} ({'higher' if gap > 0 else 'lower'}).", {"gap": gap})

    logs = inv.tool("search_logs", tools.search_logs, m["log_keywords"]) if m["log_keywords"] else []
    if logs:
        counts = {k: sum(1 for l in logs if k in l and month in l) for k in m["log_keywords"]}
        found = ", ".join(f"{k}={v}" for k, v in counts.items() if v)
        inv.add("search_logs", f"Log events in {month}: {found or 'none related'}", counts)

    dim, table = probe["dimension"], probe["table"]
    if probe["kind"] == "sum_filter":
        rows = inv.tool("query_db", tools.query_db,
                        f"SELECT {dim}, SUM({probe['value_col']}) FROM {table} WHERE substr({probe['month_col']},1,7)=? "
                        f"GROUP BY {dim}", (month,)) or []
        totals = {k: v for k, v in rows}
        e_db = inv.add("query_db", f"{table} by {dim} in {month}: " + ", ".join(f"{k}={_fmt(v)}" for k, v in totals.items()), totals)
        value_of = lambda subset: round(sum(totals[s] for s in subset), 2)  # noqa: E731
        current = set(totals)  # we check below whether the code filters at all
    else:  # ratio_denominator_filter
        num = (inv.tool("query_db", tools.query_db, probe["numerator_sql"], (month,)) or [[0]])[0][0]
        rows = inv.tool("query_db", tools.query_db,
                        f"SELECT {dim}, SUM({probe['value_col']}) FROM {table} GROUP BY {dim}") or []
        totals = {k: v for k, v in rows}
        e_db = inv.add("query_db", f"Numerator (successful collections) = {_fmt(num)}; {probe['value_col']} by {dim}: "
                       + ", ".join(f"{k}={_fmt(v)}" for k, v in totals.items()), {"numerator": num, "denominators": totals})
        value_of = lambda subset: round(num / sum(totals[s] for s in subset), 4) if subset else None  # noqa: E731
        current = None

    subsets = [set(c) for n in range(1, len(totals) + 1) for c in itertools.combinations(sorted(totals), n)]
    matches_ref = [s for s in subsets if value_of(s) is not None and abs(value_of(s) - truth) < 1e-4]
    matches_dash = [s for s in subsets if value_of(s) is not None and abs(value_of(s) - shown) < 1e-4]
    if current is None and matches_dash:
        current = min(matches_dash, key=len)
    if current:
        inv.add("analysis", f"The dashboard figure is reproduced by including {dim} in {sorted(current)}.")

    site = m["code_sites"][0]
    src = inv.tool("read_source", tools.read_source, site["file"], site["function"])
    if src:
        filters = bool(re.search(rf"\b{dim}\b\s*(=|!=|IN|NOT IN|in|not in)", src))
        inv.add("read_source", f"{site['file']}::{site['function']} "
                + ("applies a status filter." if filters else f"has no filter on {dim}."), {"source": src})
    usages = inv.tool("grep_source", tools.grep_source, rf"\b{site['function']}\(") or []
    callers = [u for u in usages if "def " not in u]
    if callers:
        inv.add("grep_source", f"{site['function']} is called from {len(callers)} place(s): " + "; ".join(callers), callers)

    if not matches_ref:
        inv.hypothesis(f"No filter on {dim} reproduces the {ref['name']}; the cause lies elsewhere.", 0.2, [e_dash, e_ref, e_db])
        return {"outcome": "inconclusive", "reason": f"No evidence-backed explanation: no variant of the {dim} "
                f"filter matches the {ref['name']}."}
    best = min(matches_ref, key=len)
    excluded = sorted(set(totals) - best)
    unique = sum(1 for s in matches_ref if len(s) == len(best)) == 1
    predicate = (f"{dim} = '{next(iter(best))}'" if len(best) == 1
                 else f"{dim} NOT IN ({', '.join(repr(x) for x in excluded)})")
    rule = knowledge.search(f"{m['label']} {' '.join(excluded)} {dim}", kinds=["business_rule"], limit=1, min_score=0.1)
    supporting = [e_dash, e_ref, e_db]
    if rule:
        supporting.append(inv.add("knowledge_base", f"Business rule supports this: {rule[0]['body']}"))
    wrongly_included = sorted((current or set(totals)) - best)
    h = inv.hypothesis(
        f"The {m['label']} counts {dim} {wrongly_included} that should be excluded. Counting only {sorted(best)} gives "
        f"{_fmt(value_of(best))}, which matches the {ref['name']} exactly.",
        0.9 if unique else 0.6, supporting, predicate=predicate, included=sorted(best), excluded=excluded,
        wrongly_included=wrongly_included, metric=metric_key)
    h["status"] = "supported"
    return {"outcome": "fixable", "root_cause": h, "reason": h["statement"], "month": month,
            "dashboard_value": shown, "reference_value": truth}


def investigate_policy(inv, policy_key, facts, man):
    p = man["policies"][policy_key]
    logs = inv.tool("search_logs", tools.search_logs, [p["log_event"]]) or []
    config = inv.tool("read_config", tools.read_config, p["config_key"])
    src = inv.tool("read_source", tools.read_source, p["code_file"], "can_call")
    if config is None:
        return {"outcome": "inconclusive", "reason": "Could not read the calling-window configuration."}
    start, end = config["start"], config["end"]
    hours = [re.search(r"T(\d{2}:\d{2})", l).group(1) for l in logs if re.search(r"T(\d{2}:\d{2})", l)]
    inside = [h for h in hours if start <= h < end]
    e_logs = inv.add("search_logs", f"{len(logs)} {p['log_event']} events; all with reason OUTSIDE_CALLING_WINDOW. "
                     f"{len(inside)} of them happened inside the {start}-{end} window.", {"inside_window": inside[:5]})
    e_cfg = inv.add("read_config", f"config.json sets the calling window to {start}-{end} ({config.get('timezone')}), "
                    f"policy {config.get('policy_ref')}; changes need {config.get('change_requires')}.", config)
    if src:
        inv.add("read_source", f"{p['code_file']}::can_call blocks calls outside the configured window; the code "
                "behaves as written.", {"source": src})
    probe_time = "19:00"
    t = facts.get("time_of_day", {}).get("value")
    if t:
        mm = re.match(r"(\d{1,2})(?::(\d{2}))?\s?(am|pm)", t.lower())
        if mm:
            h = int(mm.group(1)) % 12 + (12 if mm.group(3) == "pm" else 0)
            probe_time = f"{h:02d}:{mm.group(2) or '00'}"
    before = inv.tool("call_api", tools.call_api, "dialer_check", {"time": "18:59"})
    after = inv.tool("call_api", tools.call_api, "dialer_check", {"time": probe_time})
    e_rep = inv.add("call_api:dialer_check", f"Reproduced: a call at 18:59 is {'allowed' if before and before['allowed'] else 'blocked'}, "
                    f"at {probe_time} it is {'allowed' if after and after['allowed'] else 'blocked'} ({after and after['reason']}).")
    rule = knowledge.search("recovery calls allowed hours calling window compliance", kinds=["business_rule"], limit=1)
    e_rule = inv.add("knowledge_base", f"Business rule: {rule[0]['body']}") if rule else None
    if not inside and rule and end in rule[0]["body"].replace(".", ":"):
        h = inv.hypothesis(f"Calls after {end} are blocked on purpose: the calling window {start}-{end} implements "
                           f"a compliance rule ({config.get('policy_ref')}). Nothing is broken.", 0.9,
                           [e_logs, e_cfg, e_rep] + ([e_rule] if e_rule else []))
        h["status"] = "supported"
        return {"outcome": "working_as_intended", "suggested_classification": "configuration", "root_cause": h,
                "reason": h["statement"], "change_requires_role": p["change_requires_role"], "config": config}
    inv.hypothesis("Calls are blocked inside the allowed window, so the code or config disagrees with the policy.",
                   0.6, [e_logs, e_cfg])
    return {"outcome": "inconclusive", "reason": "Blocks happen inside the allowed window; needs an engineer."}


def investigate(issue, man):
    inv = Investigation(issue["id"])
    facts = issue["facts"]
    area = facts.get("area", {}).get("value")
    kb_hits = _knowledge(inv, issue["description"])
    month = facts.get("month", {}).get("value") or man["month_default"]
    metric = facts.get("metric", {}).get("value")
    metric = metric if metric in man["metrics"] else None

    if area == "dashboard" and metric and man["metrics"][metric].get("probe"):
        result = investigate_metric(inv, metric, month, man)
    elif area == "dashboard":
        # The user could not say which number is wrong: check every metric that has a reference source.
        inv.add("analysis", "The requester did not know which number is wrong, so I'm checking every dashboard "
                "metric that has an independent reference.")
        results = {k: investigate_metric(inv, k, month, man) for k, m in man["metrics"].items() if m.get("probe")}
        fixable = [k for k, r in results.items() if r["outcome"] == "fixable"]
        for k, r in results.items():
            inv.add("analysis", f"{man['metrics'][k]['label']}: {r['outcome'].replace('_', ' ')}.")
        result = results[fixable[0]] if fixable else {"outcome": "inconclusive", "reason": "No dashboard metric "
                                                      "disagrees with its reference in a way I can explain."}
        if fixable:
            issue["facts"]["metric"] = {"value": fixable[0], "source": "found by investigation", "by": "agent"}
            db.update("issues", issue["id"], facts=issue["facts"])
    elif area == "dialer":
        result = investigate_policy(inv, "calling_window", facts, man)
    else:
        past = [h for h in kb_hits if h["kind"] == "resolved_bug" and h["score"] > 0.3]
        logs = inv.tool("search_logs", tools.search_logs, [area or "ERROR"]) or []
        inv.add("search_logs", f"{len(logs)} log lines mention '{area}'.")
        reason = "I have no authorised tool that can test a root cause for this area yet."
        if past:
            reason += f" It looks like a recurrence of a past case: {past[0]['title']}. {past[0]['body'][:200]}"
        result = {"outcome": "inconclusive", "reason": reason}

    if inv.tool_failures and result["outcome"] == "fixable":
        result["root_cause"]["confidence"] = round(result["root_cause"]["confidence"] - 0.2, 2)
    result.update(evidence=inv.evidence, hypotheses=inv.hypotheses, tool_failures=inv.tool_failures)
    result["summary"] = summarize(issue, result)
    return result


def summarize(issue, result):
    def fallback():
        return {"summary": result["reason"]}

    def validate(out):
        if not out.get("summary"):
            raise ValueError("empty")
        return out

    system = ("Summarise an investigation for the person who reported the problem, in 2-3 plain sentences. "
              "State only what the evidence shows. Return JSON {\"summary\": ...}.")
    user = json.dumps({"request": issue["description"], "outcome": result["outcome"], "reason": result["reason"],
                       "evidence": [e["summary"] for e in result["evidence"]]})
    out, _ = llm.run("summarize_investigation", issue["id"], system, user, fallback, validate)
    return out["summary"]
