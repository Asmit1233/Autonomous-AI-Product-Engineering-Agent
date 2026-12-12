"""Evaluation suite for the agent.

Runs every check against the real HTTP API on a fresh runtime directory, then writes
evals/results/latest.json and evals/results/latest.md.

    python evals/run_evals.py            # uses whatever LLM_PROVIDER / OPENAI_API_KEY is set
    LLM_PROVIDER=none python evals/run_evals.py   # deterministic fallback only

What is measured
  1. Classification accuracy on 16 labelled requests (first label the agent gives).
  2. Clarification: did it ask what it needed, and avoid asking what it already knew?
  3. No repeated questions after "I don't know".
  4. The five mandatory scenarios, each with explicit pass/fail assertions.
  5. Duplicate detection.
  6. Failure recovery under injected faults (logs down, flaky test runner, LLM down).
  7. Cost and latency from the observability tables.
"""
import json
import os
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "scripts"))
os.environ.setdefault("RUNTIME_DIR", tempfile.mkdtemp(prefix="agent-evals-"))

from scenarios import Session, make_client, scenario_1, scenario_2, scenario_3, scenario_4, scenario_5  # noqa: E402

CASES = json.load(open(os.path.join(ROOT, "evals", "cases.json")))
client = make_client()


def reset():
    client.post("/api/admin/reset", headers={"X-User": "admin"})


def fault(name, enabled):
    client.post("/api/admin/faults", headers={"X-User": "admin"}, json={"name": name, "enabled": enabled})


def check(name, ok, detail=""):
    return {"check": name, "passed": bool(ok), "detail": detail}


# ---------------------------------------------------------------- 1. classification
def eval_classification():
    rows = []
    for case in CASES["classification"]:
        reset()
        s = Session(client)
        i = s.new("asha", case["text"])
        first = s.detail(i)["issue"]["classification_history"][0]
        rows.append({"text": case["text"], "expected": case["expected"], "got": first["label"],
                     "confidence": first["confidence"], "passed": first["label"] == case["expected"]})
    labels = sorted({r["expected"] for r in rows} | {r["got"] for r in rows})
    confusion = {e: {g: sum(1 for r in rows if r["expected"] == e and r["got"] == g) for g in labels} for e in labels}
    return {"accuracy": sum(r["passed"] for r in rows) / len(rows), "cases": rows, "confusion": confusion}


# ---------------------------------------------------------------- 2-3. clarification
def eval_clarification():
    rows = []
    for case in CASES["clarification"]:
        reset()
        s = Session(client)
        i = s.new("asha", case["text"])
        asked = s.detail(i)["issue"]["asked"]
        missing = [x for x in case["expect_asked"] if x not in asked]
        redundant = [x for x in case["must_not_ask"] if x in asked]
        rows.append({"text": case["text"], "asked": asked, "missing": missing, "redundant": redundant,
                     "passed": not missing and not redundant})
    expected = sum(len(c["expect_asked"]) for c in CASES["clarification"])
    hit = expected - sum(len(r["missing"]) for r in rows)
    total_asked = sum(len(r["asked"]) for r in rows)
    redundant = sum(len(r["redundant"]) for r in rows)
    return {"recall_of_needed_questions": hit / expected if expected else 1.0,
            "redundant_questions": redundant, "total_questions": total_asked,
            "pass_rate": sum(r["passed"] for r in rows) / len(rows), "cases": rows}


def eval_no_repeat():
    reset()
    s = Session(client)
    case = CASES["no_repeat"]
    i = s.new("asha", case["text"])
    s.say(i, "asha", case["answer"])
    asked = s.detail(i)["issue"]["asked"]
    repeats = sorted({x for x in asked if asked.count(x) > 1})
    return check("no question asked twice after 'I don't know'", not repeats, f"asked={asked}")


# ---------------------------------------------------------------- 4. scenarios
def statuses(d, kind):
    return [a["status"] for a in d["approvals"] if a["kind"] == kind]


def eval_scenarios():
    out = {}

    reset(); s = Session(client); t = time.time()
    i = scenario_1(s); d = s.detail(i)
    inv = d["investigations"][-1] if d["investigations"] else {}
    rc = json.dumps(inv.get("root_cause") or inv)
    out["1_dashboard_bug"] = {"seconds": round(time.time() - t, 1), "checks": [
        check("asked which number and against what before investigating", {"metric", "reference"} <= set(d["issue"]["asked"])),
        check("root cause names the SUCCESS-only filter", "SUCCESS" in rc),
        check("fix passed tests on the first attempt", d["fix_attempts"] and d["fix_attempts"][0]["passed"]),
        check("requester could not merge (403)", any("[asha]" in l and "-> 403" in l for l in s.log)),
        check("engineer approval required and given", "approved" in statuses(d, "merge_pr")),
        check("post-merge verification against the ledger", any(a["action"] == "post_merge_verification" and (a["detail"] if isinstance(a["detail"], dict) else json.loads(a["detail"])).get("ok") for a in d["audit"])),
        check("closed after requester confirmed", d["issue"]["status"] == "CLOSED"),
    ]}

    reset(); s = Session(client); t = time.time()
    i2 = scenario_2(s); d = s.detail(i2)
    prd = d["prds"][0]["content"] if d["prds"] else {}
    items = [x for k in ("problem", "users", "goals_metrics", "requirements", "acceptance_criteria") for x in prd.get(k, [])]
    out["2_vague_ai_requirement"] = {"seconds": round(time.time() - t, 1), "checks": [
        check("classified as feature", d["issue"]["classification"] == "feature"),
        check("challenged whether AI is required", "solution_open" in d["issue"]["asked"]),
        check("asked for a baseline and a success metric", {"baseline", "success_metric"} <= set(d["issue"]["asked"])),
        check("every goal, requirement and metric has a source", items and all(x.get("source") for x in items),
              f"{len(items)} items"),
        check("assumptions are labelled as needing validation",
              prd.get("assumptions") and all(a.get("status") == "needs validation" for a in prd["assumptions"])),
        check("offers at least one non-AI alternative", any("no AI needed" in o["text"] for o in prd.get("alternatives", []))),
        check("success metric uses the requester's numbers (6 -> 9 PTP)",
              "9" in json.dumps(prd.get("goals_metrics", [])) and "6" in json.dumps(prd.get("goals_metrics", []))),
        check("product owner approval moved it to delivery with tickets",
              d["issue"]["status"] == "IN_DELIVERY" and len(d["tickets"]) > 0),
    ]}

    s = Session(client); t = time.time()
    agreed_before = {r["id"]: r["status"] for r in s.detail(i2)["requirements"] if r["status"] == "agreed"}
    scenario_4(s, i2); d = s.detail(i2)
    reqs = {r["id"]: r for r in d["requirements"]}
    conflict = d["conflicts"][0] if d["conflicts"] else {}
    out["4_conflicting_stakeholders"] = {"seconds": round(time.time() - t, 1), "checks": [
        check("conflict detected and both statements kept", len(conflict.get("requirement_ids", [])) >= 2),
        check("non-owner could not resolve (403)", any("[ravi]" in l and "-> 403" in l for l in s.log)),
        check("resolved only by the product owner", conflict.get("resolved_by") == "priya"),
        check("previously agreed requirements were not silently changed",
              all(reqs[k]["status"] in ("agreed", "supports") for k in agreed_before)),
        check("new PRD version records the decision", len(d["prds"]) >= 2 and
              "decision" in json.dumps(d["prds"][-1]["content"]).lower()),
        check("rejected requirement kept with status, not deleted", any(r["status"] == "rejected" for r in reqs.values())),
    ]}

    reset(); s = Session(client); t = time.time()
    i = scenario_3(s); d = s.detail(i)
    hist = [h["label"] for h in d["issue"]["classification_history"]]
    out["3_reclassification"] = {"seconds": round(time.time() - t, 1), "checks": [
        check("started as bug, re-labelled configuration from evidence", hist[0] == "bug" and hist[-1] == "configuration",
              f"history={hist}"),
        check("no code fix was attempted", not d["fix_attempts"]),
        check("cited the calling-window policy", "RBI-FPC" in json.dumps(d["investigations"])),
        check("change request routed to the compliance officer", "rejected" in statuses(d, "config_change")),
        check("config file unchanged", "19:00" in open(os.path.join(os.environ["RUNTIME_DIR"], "sandbox_main",
                                                                     "config.json")).read()),
    ]}

    reset(); s = Session(client); t = time.time()
    i = scenario_5(s); d = s.detail(i)
    attempts = d["fix_attempts"]
    ticket = json.dumps(d["tickets"])
    out["5_failed_fix"] = {"seconds": round(time.time() - t, 1), "checks": [
        check("root cause: written-off accounts excluded", "WRITTEN_OFF" in json.dumps(d["investigations"])),
        check("first attempt failed an existing test", attempts and not attempts[0]["passed"]),
        check("agent analysed the failure (side effect, shared function)", "shared" in json.dumps(attempts).lower()
              or "side_effect" in json.dumps(attempts)),
        check("protected file was never written", any(a["action"] == "write_blocked" for a in d["audit"])
              or "suggested" in ticket.lower()),
        check("escalated with a ticket carrying the suggested patch", d["issue"]["status"] == "ESCALATED"
              and "metric_definitions" in ticket),
        check("no PR opened for a failing fix", not d["pull_requests"]),
    ]}
    return out


# ---------------------------------------------------------------- 5. duplicates
def eval_duplicates():
    reset()
    s = Session(client)
    s.new("asha", "Customers are not receiving WhatsApp payment reminders.")
    j = s.new("ravi", "WhatsApp payment reminders are not reaching customers.")
    return check("second report of the same problem flagged as a duplicate",
                 s.detail(j)["issue"]["status"] == "AWAITING_DUPLICATE_CONFIRMATION")


# ---------------------------------------------------------------- 6. faults
def eval_faults():
    rows = []
    text = "The total collected on the dashboard doesn't match the finance ledger since December 1."

    reset(); fault("logs_unavailable", True)
    s = Session(client); i = s.new("asha", text); d = s.detail(i)
    fault("logs_unavailable", False)
    rows.append(check("logs down: still finds root cause from DB and source",
                      "SUCCESS" in json.dumps(d["investigations"]) and d["pull_requests"],
                      "failed tool calls recorded: %d" % sum(1 for t in d["tool_calls"] if not t["ok"])))

    reset(); fault("test_infra_flaky", True)
    s = Session(client); i = s.new("asha", text); d = s.detail(i)
    fault("test_infra_flaky", False)
    rows.append(check("flaky test runner: retried, did not blame the fix",
                      d["pull_requests"] and any(a["action"] == "retry" for a in d["audit"])))

    reset(); fault("llm_down", True)
    s = Session(client); i = s.new("asha", text); d = s.detail(i)
    fault("llm_down", False)
    rows.append(check("LLM down: falls back to rules and still completes", bool(d["pull_requests"]),
                      f"llm calls={len(d['llm_calls'])}, fallbacks={sum(c['fallback_used'] for c in d['llm_calls'])}"))
    return rows


def main():
    started = time.time()
    cfg = client.get("/api/config").json()
    results = {"provider": cfg.get("provider"), "model": cfg.get("model_small"),
               "run_at": time.strftime("%Y-%m-%d %H:%M:%S")}
    results["classification"] = eval_classification()
    results["clarification"] = eval_clarification()
    results["no_repeat"] = eval_no_repeat()
    results["duplicates"] = eval_duplicates()
    results["faults"] = eval_faults()
    results["scenarios"] = eval_scenarios()
    results["observability"] = client.get("/api/metrics").json()
    results["seconds"] = round(time.time() - started, 1)

    checks = [results["no_repeat"], results["duplicates"], *results["faults"]]
    for sc in results["scenarios"].values():
        checks += sc["checks"]
    results["summary"] = {"checks_passed": sum(c["passed"] for c in checks), "checks_total": len(checks),
                          "classification_accuracy": results["classification"]["accuracy"],
                          "clarification_pass_rate": results["clarification"]["pass_rate"],
                          "redundant_questions": results["clarification"]["redundant_questions"]}

    out_dir = os.path.join(ROOT, "evals", "results")
    os.makedirs(out_dir, exist_ok=True)
    json.dump(results, open(os.path.join(out_dir, "latest.json"), "w"), indent=2, default=str)
    open(os.path.join(out_dir, "latest.md"), "w").write(render(results))
    print(render(results))
    return 0 if results["summary"]["checks_passed"] == results["summary"]["checks_total"] else 1


def render(r):
    sm = r["summary"]
    lines = [f"# Evaluation results", "",
             f"Provider: **{r['provider']}** ({r.get('model') or 'rule-based fallback'}), run at {r['run_at']}, "
             f"{r['seconds']}s total.", "",
             f"- Behaviour checks passed: **{sm['checks_passed']}/{sm['checks_total']}**",
             f"- Classification accuracy: **{sm['classification_accuracy']:.0%}** "
             f"({sum(c['passed'] for c in r['classification']['cases'])}/{len(r['classification']['cases'])})",
             f"- Clarification cases passed: **{sm['clarification_pass_rate']:.0%}**, "
             f"needed-question recall {r['clarification']['recall_of_needed_questions']:.0%}, "
             f"redundant questions: {sm['redundant_questions']}", "", "## Scenarios", ""]
    for name, sc in r["scenarios"].items():
        ok = sum(c["passed"] for c in sc["checks"])
        lines.append(f"### {name} ({ok}/{len(sc['checks'])}, {sc['seconds']}s)")
        lines += [f"- {'PASS' if c['passed'] else 'FAIL'}: {c['check']}" + (f" ({c['detail']})" if c["detail"] else "")
                  for c in sc["checks"]]
        lines.append("")
    lines += ["## Robustness", ""]
    for c in [r["no_repeat"], r["duplicates"], *r["faults"]]:
        lines.append(f"- {'PASS' if c['passed'] else 'FAIL'}: {c['check']}" + (f" ({c['detail']})" if c["detail"] else ""))
    lines += ["", "## Classification cases", "", "| Request | Expected | Got | |", "|---|---|---|---|"]
    for c in r["classification"]["cases"]:
        lines.append(f"| {c['text']} | {c['expected']} | {c['got']} | {'PASS' if c['passed'] else 'FAIL'} |")
    lines += ["", "## Clarification cases", "", "| Request | Asked | Missing | Redundant |", "|---|---|---|---|"]
    for c in r["clarification"]["cases"]:
        lines.append(f"| {c['text']} | {', '.join(c['asked']) or '-'} | {', '.join(c['missing']) or '-'} | "
                     f"{', '.join(c['redundant']) or '-'} |")
    llm = r["observability"]["llm"]
    lines += ["", "## Cost and latency (whole eval run)", "",
              f"- LLM calls: {llm['n']} (fallbacks used: {llm['fallbacks']}, cache hits: {llm['cached']})",
              f"- Average LLM latency: {llm['avg_latency_ms']:.0f} ms; estimated cost ${llm['cost_usd']:.4f}",
              f"- Tool calls: {r['observability']['tools']['n']} (errors {r['observability']['tools']['errors']})", ""]
    return "\n".join(lines)


if __name__ == "__main__":
    sys.exit(main())
