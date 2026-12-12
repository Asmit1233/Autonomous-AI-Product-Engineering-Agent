"""Propose a fix, test it in a throwaway workspace, learn from failures, then open a PR or escalate.

Loop per attempt:
  1. pick the next permitted code site for the supported hypothesis,
  2. patch it in a fresh workspace copy and add a regression test built from the evidence,
  3. run the whole test suite,
  4. pass -> open a PR for human review (never merged by the agent),
     fail -> analyse which tests failed, record the assumption that turned out wrong, try the next site.
Stops after MAX_ATTEMPTS or when no permitted site is left, then escalates with everything it learned.
"""
import os
import re

from app import audit, db
from app.agent import tools

MAX_ATTEMPTS = 3


# ---------------- patch strategies ----------------

def patch_sql_where(source, function, predicate):
    """Add a predicate to the SQL string inside `function`."""
    fn = tools.function_source(source, function)
    lines = fn.splitlines()
    for i, line in enumerate(lines):
        if re.search(r"\bWHERE\b", line) and '"' in line:
            j = line.rindex('"')
            lines[i] = line[:j] + f" AND {predicate}" + line[j:]
            break
        if re.search(r"\bFROM\s+\w+", line) and '"' in line:
            j = line.rindex('"')
            lines[i] = line[:j] + f" WHERE {predicate}" + line[j:]
            break
    else:
        raise ValueError(f"no SQL found in {function}")
    return source.replace(fn, "\n".join(lines))


def patch_python_status_filter(source, function, excluded):
    fn = tools.function_source(source, function)
    new = re.sub(r'(\w+)\["status"\]\s*!=\s*"\w+"',
                 lambda m: f'{m.group(1)}["status"] not in ({", ".join(repr(x) for x in excluded)})', fn)
    if new == fn:
        raise ValueError(f"no status filter found in {function}")
    return source.replace(fn, new)


def build_patch(site, hypothesis, root):
    with open(os.path.join(root, site["file"])) as f:
        before = f.read()
    if site["kind"] == "sql_where":
        after = patch_sql_where(before, site["function"], hypothesis["predicate"])
    else:
        after = patch_python_status_filter(before, site["function"], hypothesis["excluded"])
    return before, after


def regression_test(issue_id, man, metric_key, month):
    spec = man["metrics"][metric_key]["regression_test"]
    module, func = spec["module"], spec["function"]
    return (f'"""Regression test written by the AI agent for issue #{issue_id} from the investigation evidence."""\n'
            f"from {module.rsplit('.', 1)[0]} import {module.rsplit('.', 1)[1]}\n"
            f"from tests.fixtures import make_db, {spec['reference_helper']}\n\n\n"
            f"def test_issue_{issue_id}_{func}_matches_reference():\n"
            f"    conn = make_db()\n"
            f"    assert {module.rsplit('.', 1)[1]}.{func}(conn, \"{month}\") == {spec['reference_helper']}(conn, \"{month}\")\n")


def analyse_failure(result, regression_name, site, issue_id):
    """Turn a red test run into a statement about which assumption was wrong."""
    failed = result["failed_tests"]
    if result.get("infra_error"):
        return {"kind": "infrastructure", "assumption": None,
                "text": "The test runner itself failed twice, so the result says nothing about the fix."}
    if any(regression_name in f for f in failed):
        return {"kind": "hypothesis_wrong", "assumption": "the supported hypothesis explains the reference number",
                "text": "The regression test still fails, so the change does not reproduce the reference number."}
    callers = [h for h in tools.grep_source(issue_id, rf"\b{site['function']}\(") if "def " not in h]
    return {"kind": "side_effect",
            "assumption": f"changing {site['function']} only affects the reported metric",
            "text": (f"The regression test passes, but {len(failed)} existing test(s) now fail: {', '.join(failed)}. "
                     f"{site['function']} is shared ({len(callers)} caller(s): {'; '.join(callers)}), so the change "
                     f"leaks into other behaviour. That assumption was wrong; the fix belongs in a narrower place.")}


# ---------------- main loop ----------------

def resolve(issue, investigation, man):
    """Returns {'outcome': 'pr_opened'|'escalated', ...}."""
    issue_id = issue["id"]
    h = investigation["root_cause"]
    metric_key = h["metric"]
    month = investigation["month"]
    sites = man["metrics"][metric_key]["code_sites"]
    attempts, suggestions, revisited = [], [], []
    regression_name = f"test_issue_{issue_id}_"
    test_file = f"tests/test_regression_issue_{issue_id}.py"
    attempt_no = 0

    for site in sites:
        if tools.is_protected(site["file"]):
            before, after = build_patch(site, h, tools.MAIN)
            suggestions.append({"file": site["file"], "owner": man["protected_paths"][site["file"]],
                                "diff": tools.unified_diff(site["file"], before, after)})
            audit.log(issue_id, "agent", "fix_site_not_permitted",
                      {"file": site["file"], "reason": man["protected_paths"][site["file"]]})
            continue
        if attempt_no >= MAX_ATTEMPTS:
            break
        attempt_no += 1
        ws = tools.create_workspace(issue_id, attempt_no)
        before, after = build_patch(site, h, ws)
        tools.write_file(issue_id, ws, site["file"], after)
        tools.write_file(issue_id, ws, test_file, regression_test(issue_id, man, metric_key, month))
        result = tools.run_tests(issue_id, ws)
        diff = tools.unified_diff(site["file"], before, after)
        test_diff = tools.unified_diff(test_file, "", regression_test(issue_id, man, metric_key, month))
        analysis = None if result["passed"] else analyse_failure(result, regression_name, site, issue_id)
        db.insert("fix_attempts", issue_id=issue_id, attempt_no=attempt_no, hypothesis=h["statement"],
                  file=site["file"], diff=diff + test_diff, passed=int(result["passed"]), test_output=result["output"],
                  failed_tests=result["failed_tests"], analysis=analysis or {}, created_at=db.now())
        attempts.append({"attempt": attempt_no, "file": site["file"], "passed": result["passed"],
                         "failed_tests": result["failed_tests"], "analysis": analysis})
        audit.log(issue_id, "agent", "fix_attempt", attempts[-1])
        if result["passed"]:
            pr_id = db.insert("pull_requests", issue_id=issue_id, title=f"Fix #{issue_id}: {h['statement'][:80]}",
                              branch=f"agent/issue-{issue_id}-attempt-{attempt_no}",
                              files={site["file"]: after, test_file: regression_test(issue_id, man, metric_key, month)},
                              diff=diff + test_diff, test_summary=result["output"][-600:], status="open",
                              created_at=db.now())
            approval_id = db.insert("approvals", issue_id=issue_id, kind="merge_pr", ref_id=pr_id,
                                    requested_role="engineer", status="pending",
                                    summary=f"Review and merge PR #{pr_id} (all tests pass)", created_at=db.now())
            audit.log(issue_id, "agent", "pr_opened", {"pr": pr_id, "approval": approval_id})
            return {"outcome": "pr_opened", "pr_id": pr_id, "attempts": attempts, "revisited": revisited}
        if analysis and analysis["assumption"]:
            revisited.append(analysis["text"])
            audit.log(issue_id, "agent", "assumption_revisited", analysis)
        if analysis and analysis["kind"] == "hypothesis_wrong":
            h["status"] = "rejected"
            break

    return escalate(issue, investigation, attempts, suggestions, revisited, man)


def escalate(issue, investigation, attempts, suggestions, revisited, man):
    issue_id = issue["id"]
    owner = suggestions[0]["owner"] if suggestions else "engineering"
    lines = [f"Escalation package for issue #{issue_id}: {issue['description']}",
             f"Investigation: {investigation['reason']}",
             "Evidence: " + " | ".join(e["summary"] for e in investigation["evidence"][:8])]
    for a in attempts:
        lines.append(f"Attempt {a['attempt']} on {a['file']}: {'passed' if a['passed'] else 'failed'} "
                     f"{a['failed_tests']}. {a['analysis']['text'] if a['analysis'] else ''}")
    for s in suggestions:
        lines.append(f"Suggested change in protected file {s['file']} (owner: {s['owner']}):\n{s['diff']}")
    detail = "\n".join(lines)
    ticket_id = db.insert("tickets", issue_id=issue_id, title=f"Escalated: {issue['title']}", detail=detail,
                          owner_role="engineer", status="todo",
                          blocked_by=f"needs sign-off from {owner}" if suggestions else None,
                          created_at=db.now(), updated_at=db.now())
    db.insert("followups", issue_id=issue_id, to_role="engineer", status="open", created_at=db.now(),
              message=f"Issue #{issue_id} escalated to you with a full investigation (ticket #{ticket_id}).")
    audit.log(issue_id, "agent", "escalated", {"ticket": ticket_id, "attempts": len(attempts),
                                               "suggestions": [s["file"] for s in suggestions]})
    return {"outcome": "escalated", "ticket_id": ticket_id, "attempts": attempts, "suggestions": suggestions,
            "revisited": revisited, "owner": owner}
