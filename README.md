# AI Product & Engineering Agent (MVP)

A working platform where anyone can describe a problem in plain language and an AI agent takes it from
there: it asks the follow-up questions it actually needs, classifies the request, investigates bugs against
a real (sandboxed) system, writes and tests a fix, asks a human to approve the merge, writes PRDs for new
features, handles conflicting stakeholders, and tracks the work afterwards.

> **Everything the agent investigates and fixes is a sandbox.** `sandbox/` is a small, self-contained
> "collections management" app (dashboard, finance ledger, MIS report, dialer) with seeded data, logs and
> two deliberately planted bugs. Tickets, PRs and follow-ups are records in the platform's own database,
> not real Jira/GitHub. Nothing touches a production system.

## Quick start

```bash
pip install -r requirements.txt

# Optional: real LLM. Without a key the app runs fully on its rule-based fallback.
export OPENAI_API_KEY=sk-...          # LLM_PROVIDER defaults to openai when this is set

uvicorn app.main:app --port 8000
# open http://localhost:8000
```

Docker: `docker build -t ai-pe-agent . && docker run -p 8000:8000 -e OPENAI_API_KEY=$OPENAI_API_KEY ai-pe-agent`

Other commands:

| What | Command |
|---|---|
| Run the five mandatory scenarios end to end (prints transcripts) | `python scripts/scenarios.py` (or `... 3` for one) |
| Run the evaluation suite (writes `evals/results/latest.md`) | `python evals/run_evals.py` |
| Platform unit tests (RBAC, read-only SQL, protected files) | `pytest -q tests` |
| Sandbox app's own tests | `cd sandbox && pytest -q tests` |

The UI has a user picker (top right). Each demo user has a role:

| User | Role | Can |
|---|---|---|
| Asha | requester | raise issues, answer questions, confirm fixes |
| Ravi | ops manager | same as requester, adds PRD input |
| Priya | product owner | approve PRDs, resolve requirement conflicts |
| Dev | engineer | approve and merge PRs |
| Meera | compliance officer | approve or reject configuration changes |
| Admin | admin | inject faults, reset the demo |

## Which parts use the LLM, and what happens without it

Every AI step goes through `app/llm.py`, which calls the configured provider (OpenAI by default; Anthropic and
Gemini are also wired) and **validates the JSON it returns**. If there is no key, the call fails, times out,
or the answer fails validation twice, a deterministic rule-based function produces the same shape of answer.
The badge in the header shows which mode is active, and every call is logged with latency, tokens, cost and
whether the fallback was used (Observability tab).

| Step | LLM used for | Fallback |
|---|---|---|
| `extract_facts` | pull facts out of free text | regex slot rules in `clarifier.py` |
| `ask_questions` | phrase follow-up questions naturally | question templates |
| `classify` | label + reasoning | keyword rules + past human corrections |
| `summarize_investigation` | plain-language summary of evidence | template summary |
| `write_prd` | draft the PRD (validated: every item must cite a source) | structured PRD from stated facts |
| `detect_conflict` | decide whether two requirements clash | topic lexicon |

**Deliberately not done by the LLM:** deciding the root cause, deciding whether a fix is safe, permissions,
and approvals. Root causes are accepted only when the evidence reproduces the reference number exactly
(see the decision log), and fixes are accepted only when tests pass. So the LLM can make the conversation
better, but it cannot talk the system into a wrong fix.

**Honest status:** the evaluation results in this repo were produced in fallback mode (`LLM_PROVIDER=none`),
because no API key was available while building it. The OpenAI path is implemented and validated defensively,
but run `python evals/run_evals.py` with your key to get the numbers for LLM mode.

## What it does (mapped to the assignment)

| Requirement | Where |
|---|---|
| A. Requirement gathering: contextual questions, challenges assumptions, never re-asks, knows when to stop | `app/agent/clarifier.py`: required slots per request type, facts remembered with who said them, "I don't know" recorded, max 3 rounds |
| B. Classification with reasons, revisited on new information | `app/agent/classifier.py`; full history kept; reclassified from evidence (scenario 3) or by a human override, which is stored and reused |
| C. Autonomous bug resolution | `investigator.py` (logs, APIs, read-only DB, source, business rules), `resolver.py` (isolated workspace, regression test from evidence, test run, PR, escalation) |
| D. PM work: PRD, alternatives, edge cases, acceptance criteria, metrics, approval, tickets | `product.py`, versioned PRDs, approval by product owner creates tickets |
| E. Ownership after hand-off | `followups.py`: reminders, blocked tickets, reopen, requester confirmation, full audit trail |
| F. Learning | `knowledge.py`: closed bugs, PRDs, docs, human classification corrections and PR rejections are stored and searched; duplicates detected |
| RBAC, human-in-the-loop | `rbac.py` enforced in the API; the agent's own permission set has no merge, config write or protected-file write |
| Observability | `audit_log`, `tool_calls`, `llm_calls` tables; `/api/metrics`; Observability tab |
| Failure recovery | LLM retry then fallback; test-runner retry; tool failures recorded and the investigation continues; agent crashes escalate to a human |
| Evaluation | `evals/` (see below) |

## The five scenarios

`docs/DEMO_SCRIPT.md` has the exact text to type for each, for the recording. In short:

1. **"The collection dashboard is showing incorrect numbers."** Asks which number and against what, finds that
   the total counts failed, pending and reversed payments (planted bug 1), proves it (counting only SUCCESS
   gives exactly the ledger figure), writes a regression test, opens PR #1. Asha cannot merge it (403); Dev
   approves; the agent verifies the live number after the merge and closes when Asha confirms.
2. **"We need AI to improve agent productivity."** Classified as a feature, asks who, what problem, whether
   AI is actually required, the baseline and the target. Writes a PRD where every line cites its source,
   assumptions are marked "needs validation", and a non-AI alternative is offered. Priya approves; tickets are created.
3. **"Calls blocked after 7 PM, please fix."** Starts as a bug, then the logs, config and business rule show
   the block is the regulatory calling window, so it is reclassified as configuration, nothing is "fixed", and
   the exception request goes to Meera (compliance), who rejects it.
4. **Conflicting stakeholders.** Ravi wants AI notes saved automatically; the PRD already says agents review
   them. The agent keeps both, opens a conflict, refuses Ravi's attempt to resolve it, and only Priya can
   decide. The decision and the rejected option are recorded in a new PRD version.
5. **Fix fails tests.** Recovery rate is wrong because written-off accounts are counted (planted bug 2). The
   first fix passes its own regression test but breaks another test. The agent works out that the function
   is shared, that the right place is a finance-owned protected file it may not edit, and escalates with a
   ticket containing the evidence, the failed attempt and a suggested patch.

## Evaluation

`python evals/run_evals.py` runs everything through the real API on a fresh database. Latest results
(fallback mode) are in [`evals/results/latest.md`](evals/results/latest.md):

- 37/37 behaviour checks pass (scenario assertions, no-repeat, duplicates, three injected faults)
- Classification 16/16, clarification 5/5 with 0 redundant questions

Read these numbers with care: the cases were written alongside the rules, so they show the system does what
it was designed to do, not how it generalises. See known limitations.

## Documentation

- [Architecture](docs/ARCHITECTURE.md)
- [Decision log](docs/DECISION_LOG.md)
- [Known limitations](docs/KNOWN_LIMITATIONS.md)
- [Demo script](docs/DEMO_SCRIPT.md)

## Layout

```
app/            platform: API (main.py), LLM layer, RBAC, audit, knowledge base, DB
app/agent/      clarifier, classifier, investigator, resolver, product (PRD), orchestrator, follow-ups, tools
app/static/     web UI (plain HTML/JS, no build step)
sandbox/        the simulated collections app the agent investigates (+ manifest.json describing it)
evals/          test cases, runner, results
scripts/        scenarios.py: the five mandatory scenarios, scripted
tests/          platform unit tests
runtime/        created at start: SQLite DB, working copy of the sandbox, fix workspaces (git-ignored)
```
