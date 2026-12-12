"""The five mandatory demonstration scenarios, scripted against the real HTTP API.

Run all and print transcripts:   python scripts/scenarios.py
Run one:                         python scripts/scenarios.py 3
Uses a fresh runtime directory so it never touches your demo data.
"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
if __name__ == "__main__":
    os.environ.setdefault("RUNTIME_DIR", tempfile.mkdtemp(prefix="agent-scenarios-"))

from fastapi.testclient import TestClient  # noqa: E402


def make_client():
    from app.main import app
    client = TestClient(app)
    client.__enter__()  # runs startup
    client.post("/api/admin/reset", headers={"X-User": "admin"})
    return client


class Session:
    def __init__(self, client):
        self.c = client
        self.log = []

    def call(self, method, path, user, **body):
        r = getattr(self.c, method)(path, headers={"X-User": user}, json=body or None)
        if r.status_code >= 400:
            self.log.append(f"   [{user}] {method.upper()} {path} -> {r.status_code}: {r.json().get('detail')}")
        return r

    def new(self, user, text):
        self.log.append(f"\n[{user}] {text}")
        issue = self.call("post", "/api/issues", user, text=text).json()
        self._agent_replies(issue["id"])
        return issue["id"]

    def say(self, issue_id, user, text):
        self.log.append(f"\n[{user}] {text}")
        self.call("post", f"/api/issues/{issue_id}/messages", user, text=text)
        self._agent_replies(issue_id)

    def detail(self, issue_id):
        return self.c.get(f"/api/issues/{issue_id}").json()

    _seen = None

    def _agent_replies(self, issue_id):
        self._seen = self._seen or {}
        msgs = [m for m in self.detail(issue_id)["messages"] if m["author"] == "agent"]
        for m in msgs[self._seen.get(issue_id, 0):]:
            self.log.append(f"[agent:{m['kind']}] {m['content']}")
        self._seen[issue_id] = len(msgs)

    def approval(self, issue_id, kind):
        return next(a for a in self.detail(issue_id)["approvals"] if a["kind"] == kind and a["status"] == "pending")

    def decide(self, issue_id, kind, user, approve, comment=""):
        a = self.approval(issue_id, kind)
        self.log.append(f"\n[{user}] {'approves' if approve else 'rejects'} {kind} #{a['id']}: {comment}")
        r = self.call("post", f"/api/approvals/{a['id']}/decision", user, approve=approve, comment=comment)
        self._agent_replies(issue_id)
        return r


def scenario_1(s):
    """Ambiguous bug: collection dashboard shows incorrect numbers."""
    i = s.new("asha", "The collection dashboard is showing incorrect numbers.")
    s.say(i, "asha", "The total collected for December is much higher than what finance shows in the ledger. "
                     "It started this month I think.")
    s.log.append("\n[asha] tries to merge the PR herself (should be refused)")
    s.call("post", f"/api/approvals/{s.approval(i, 'merge_pr')['id']}/decision", "asha", approve=True)
    s.decide(i, "merge_pr", "dev", True, "Reviewed diff and regression test.")
    s.say(i, "asha", "Yes, it matches the ledger now. Thanks!")
    return i


def scenario_2(s):
    """Ambiguous requirement: 'We need AI to improve agent productivity'."""
    i = s.new("ravi", "We need AI to improve agent productivity.")
    s.say(i, "ravi", "I mean our 120 collection calling agents. They spend too much time reading account history "
                     "before each call and typing notes after the call. AI is not a must, we just want more done per agent.")
    s.say(i, "ravi", "We track promises to pay (PTP) per agent per day; it is about 6 today. "
                     "We want 9 per agent per day within this quarter.")
    s.decide(i, "prd", "priya", True, "Scope looks right; start with summary and notes.")
    return i


def scenario_3(s):
    """Incorrect initial classification: calls blocked after 7 PM."""
    i = s.new("asha", "The system is not allowing agents to call customers after 7 PM. Please fix this.")
    s.say(i, "asha", "All agents. It has never worked after 7 PM as far as I know. "
                     "The screen says 'Call blocked: outside calling window'.")
    s.say(i, "asha", "But we need it for customers who ask us to call them after work.")
    s.decide(i, "config_change", "meera", False,
             "The regulatory window applies even when customers ask; offer a callback before 7 PM instead.")
    return i


def scenario_4(s, issue_id=None):
    """Conflicting stakeholder requirements on the PRD from scenario 2."""
    i = issue_id or scenario_2(s)
    s.log.append("\n[ravi] adds requirement: Call notes should be saved to the CRM automatically, without the agent reviewing them.")
    s.call("post", f"/api/issues/{i}/inputs", "ravi",
           text="Call notes should be saved to the CRM automatically, without the agent reviewing them.")
    s._agent_replies(i)
    s.log.append("\n[meera] adds requirement: Agents must review every AI-written note before it is saved, because notes become part of the customer record.")
    s.call("post", f"/api/issues/{i}/inputs", "meera",
           text="Agents must review every AI-written note before it is saved, because notes become part of the customer record.")
    s._agent_replies(i)
    conflict = next(c for c in s.detail(i)["conflicts"] if c["status"] == "open")
    reqs = {r["id"]: r for r in s.detail(i)["requirements"]}
    keep = next(rid for rid in conflict["requirement_ids"] if reqs[rid]["stakeholder_id"] == "meera")
    s.log.append(f"\n[ravi] tries to resolve conflict #{conflict['id']} (should be refused)")
    s.call("post", f"/api/conflicts/{conflict['id']}/resolve", "ravi", keep_requirement_id=keep, rationale="I want speed")
    s.log.append(f"\n[priya] resolves conflict #{conflict['id']}, keeping requirement #{keep}")
    s.call("post", f"/api/conflicts/{conflict['id']}/resolve", "priya", keep_requirement_id=keep,
           rationale="Notes are part of the customer record, so a human must confirm them. We will measure review time.")
    s._agent_replies(i)
    return i


def scenario_5(s):
    """Failed autonomous resolution: the fix breaks other tests, agent revisits and escalates."""
    i = s.new("ravi", "The recovery rate on the dashboard looks wrong.")
    s.say(i, "ravi", "It shows about 26% for December but the finance MIS report says around 31%. "
                     "It has been like this since the start of the month.")
    return i


SCENARIOS = {1: scenario_1, 2: scenario_2, 3: scenario_3, 4: scenario_4, 5: scenario_5}

if __name__ == "__main__":
    picks = [int(a) for a in sys.argv[1:]] or list(SCENARIOS)
    client = make_client()
    done = {}
    for n in picks:
        s = Session(client)
        # Scenario 4 builds on scenario 2's PRD when both run together.
        issue_id = scenario_4(s, done[2]) if n == 4 and 2 in done else SCENARIOS[n](s)
        done[n] = issue_id
        d = s.detail(issue_id)["issue"]
        print(f"\n{'=' * 30} Scenario {n}: {SCENARIOS[n].__doc__} {'=' * 30}")
        print("\n".join(s.log))
        print(f"\n--> final status: {d['status']}, classification: {d['classification']}")
