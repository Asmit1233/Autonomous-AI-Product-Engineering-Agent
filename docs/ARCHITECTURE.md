# Architecture

One FastAPI service, one SQLite database, a plain-JavaScript UI, and a sandboxed application for the agent
to investigate. The agent is a single orchestrator calling focused modules, not a team of agents.

```mermaid
flowchart LR
    U[User in web UI<br/>picks a role] -->|X-User header| API[FastAPI<br/>app/main.py]
    API --> RBAC{rbac.require}
    RBAC -->|403 + audit| U
    RBAC --> ORCH[Orchestrator<br/>state machine]

    ORCH --> CLAR[Clarifier<br/>facts, questions]
    ORCH --> CLS[Classifier]
    ORCH --> INV[Investigator<br/>evidence gate]
    ORCH --> RES[Resolver<br/>fix, test, PR]
    ORCH --> PM[Product<br/>PRD, conflicts]
    ORCH --> FU[Follow-ups]

    CLAR & CLS & INV & PM --> LLM[llm.run<br/>OpenAI / Anthropic / Gemini]
    LLM -.->|no key, error,<br/>invalid JSON| FB[Rule-based fallback]

    INV & RES --> TOOLS[Agent tools<br/>permission-checked]
    TOOLS -->|read only| SB[(Sandbox app<br/>logs, API, DB, source, config)]
    TOOLS -->|write| WS[Isolated workspace<br/>runtime/workspaces]
    WS -->|pytest| TESTS[Sandbox tests]

    RES -->|PR record| APPR[Approval queue]
    APPR -->|engineer approves| MERGE[Merge into sandbox<br/>+ post-merge verify]

    ORCH & TOOLS & LLM --> OBS[(audit_log, tool_calls,<br/>llm_calls)]
    ORCH <--> KB[(Knowledge base<br/>TF-IDF search)]
    ORCH <--> DB[(SQLite: issues, PRDs,<br/>requirements, tickets...)]
```

## Request lifecycle

```mermaid
stateDiagram-v2
    [*] --> CLARIFYING: new request
    [*] --> AWAITING_DUPLICATE_CONFIRMATION: looks like an existing issue
    CLARIFYING --> INVESTIGATING: bug, enough facts
    CLARIFYING --> AWAITING_PRD_APPROVAL: feature/enhancement, PRD drafted
    INVESTIGATING --> AWAITING_PR_APPROVAL: root cause proven, tests pass
    INVESTIGATING --> INFORMED_WORKING_AS_INTENDED: policy, reclassified as configuration
    INVESTIGATING --> ESCALATED: fix fails or needs a protected file
    INVESTIGATING --> CANNOT_REPRODUCE
    INFORMED_WORKING_AS_INTENDED --> AWAITING_CONFIG_APPROVAL: requester still wants a change
    AWAITING_CONFIG_APPROVAL --> CLOSED: compliance decides
    AWAITING_PR_APPROVAL --> AWAITING_REQUESTER_CONFIRMATION: engineer merges, numbers verified
    AWAITING_REQUESTER_CONFIRMATION --> CLOSED: requester confirms
    AWAITING_REQUESTER_CONFIRMATION --> REOPENED: still wrong
    REOPENED --> INVESTIGATING
    AWAITING_PRD_APPROVAL --> IN_DELIVERY: product owner approves, tickets created
    IN_DELIVERY --> AWAITING_DECISION: conflicting stakeholder input
    AWAITING_DECISION --> IN_DELIVERY: product owner resolves
    IN_DELIVERY --> AWAITING_REQUESTER_CONFIRMATION: all tickets done
```

## Components

| Module | Responsibility |
|---|---|
| `app/main.py` | HTTP API, acting user from `X-User`, permission checks, serves the UI |
| `app/rbac.py` | roles, permissions, approval roles; the agent's own (smaller) permission set |
| `app/llm.py` | provider calls, JSON validation, one retry, fallback, cache, cost/latency logging |
| `app/agent/orchestrator.py` | the state machine above; every status change and message is audited |
| `app/agent/clarifier.py` | required facts ("slots") per request type, extraction, question planning, no re-asking |
| `app/agent/classifier.py` | label + reason + confidence + alternatives; consults past human corrections first |
| `app/agent/investigator.py` | gathers numbered evidence (E1, E2...) from logs, APIs, DB, source, rules; proposes hypotheses |
| `app/agent/resolver.py` | patches in a throwaway workspace, generates a regression test, runs tests, analyses failures, retries or escalates |
| `app/agent/product.py` | PRD drafting and validation, alternatives catalogue, conflict detection |
| `app/agent/followups.py` | reminders for pending approvals, blocked tickets, delivery progress |
| `app/agent/tools.py` | every tool the agent can use, each permission-checked and timed |
| `app/knowledge.py` | TF-IDF search over docs, business rules, past bugs, PRDs, corrections |
| `sandbox/manifest.json` | describes the target system to the agent: metrics, references, probes, code sites, protected paths, test command |

## Key design points

**Context management.** The agent never sends whole conversations to the model. Each step gets the
structured facts gathered so far (with who said each one), the last questions asked, and only the evidence
relevant to that step. Facts persist in `issues.facts`, so a new session or a restart loses nothing.

**Evidence gate.** A root cause is only accepted when the agent can reproduce the dashboard's wrong number
*and* the reference number exactly by changing one filter. That turns "the LLM thinks it's the status filter"
into something checkable.

**Safe changes.** Fixes are written only inside `runtime/workspaces/issue-N/attempt-M`. Protected paths
(finance-owned metric definitions, the compliance config) are refused by the tool itself, not by a prompt.
Nothing reaches the "main" sandbox until an engineer approves the PR, and after the merge the agent re-reads
the live number and compares it with the reference.

**Cost and latency.** Cheap model for extraction and classification, larger model only for PRDs; responses
are cached by prompt hash; every call's tokens, latency and estimated cost are stored and shown in the
Observability tab.
