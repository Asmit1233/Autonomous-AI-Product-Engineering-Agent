# Evaluation results

Provider: **none** (rule-based fallback), run at 2026-12-12 17:30:01, 5.3s total.

- Behaviour checks passed: **37/37**
- Classification accuracy: **100%** (16/16)
- Clarification cases passed: **100%**, needed-question recall 100%, redundant questions: 0

## Scenarios

### 1_dashboard_bug (7/7, 0.5s)
- PASS: asked which number and against what before investigating
- PASS: root cause names the SUCCESS-only filter
- PASS: fix passed tests on the first attempt
- PASS: requester could not merge (403)
- PASS: engineer approval required and given
- PASS: post-merge verification against the ledger
- PASS: closed after requester confirmed

### 2_vague_ai_requirement (8/8, 0.1s)
- PASS: classified as feature
- PASS: challenged whether AI is required
- PASS: asked for a baseline and a success metric
- PASS: every goal, requirement and metric has a source (14 items)
- PASS: assumptions are labelled as needing validation
- PASS: offers at least one non-AI alternative
- PASS: success metric uses the requester's numbers (6 -> 9 PTP)
- PASS: product owner approval moved it to delivery with tickets

### 4_conflicting_stakeholders (6/6, 0.1s)
- PASS: conflict detected and both statements kept
- PASS: non-owner could not resolve (403)
- PASS: resolved only by the product owner
- PASS: previously agreed requirements were not silently changed
- PASS: new PRD version records the decision
- PASS: rejected requirement kept with status, not deleted

### 3_reclassification (5/5, 0.2s)
- PASS: started as bug, re-labelled configuration from evidence (history=['bug', 'configuration'])
- PASS: no code fix was attempted
- PASS: cited the calling-window policy
- PASS: change request routed to the compliance officer
- PASS: config file unchanged

### 5_failed_fix (6/6, 0.5s)
- PASS: root cause: written-off accounts excluded
- PASS: first attempt failed an existing test
- PASS: agent analysed the failure (side effect, shared function)
- PASS: protected file was never written
- PASS: escalated with a ticket carrying the suggested patch
- PASS: no PR opened for a failing fix

## Robustness

- PASS: no question asked twice after 'I don't know' (asked=['metric', 'reference', 'since_when'])
- PASS: second report of the same problem flagged as a duplicate
- PASS: logs down: still finds root cause from DB and source (failed tool calls recorded: 1)
- PASS: flaky test runner: retried, did not blame the fix
- PASS: LLM down: falls back to rules and still completes (llm calls=3, fallbacks=3)

## Classification cases

| Request | Expected | Got | |
|---|---|---|---|
| The dashboard is not working. | bug | bug | PASS |
| Customers are not receiving WhatsApp messages. | bug | bug | PASS |
| The dialer is very slow. | bug | bug | PASS |
| Collection numbers are not matching. | bug | bug | PASS |
| The collection dashboard is showing incorrect numbers. | bug | bug | PASS |
| We need an option to download reports. | enhancement | enhancement | PASS |
| We need AI to improve agent productivity. | feature | feature | PASS |
| We need to improve agent productivity. | feature | feature | PASS |
| Please add a filter by team on the collection dashboard. | enhancement | enhancement | PASS |
| We want a mobile app for field agents to log visits. | feature | feature | PASS |
| Agent-wise totals are wrong for Rohan. | bug | bug | PASS |
| The system is not allowing agents to call customers after 7 PM. Please fix this. | bug | bug | PASS |
| Can we change the calling hours setting to allow calls until 8 PM? | configuration | configuration | PASS |
| Supervisors need permission to reassign accounts between agents. | configuration | configuration | PASS |
| Build a chatbot so customers can ask about their dues. | feature | feature | PASS |
| Export the agent performance report to Excel as well. | enhancement | enhancement | PASS |

## Clarification cases

| Request | Asked | Missing | Redundant |
|---|---|---|---|
| The collection dashboard is showing incorrect numbers. | metric, reference, since_when | - | - |
| The total collected on the dashboard doesn't match the finance ledger since December 1. | - | - | - |
| The system is not allowing agents to call customers after 7 PM. Please fix this. | since_when, error_message, scope | - | - |
| We need AI to improve agent productivity. | business_problem, affected_users, solution_open | - | - |
| We need to improve agent productivity. | business_problem, affected_users, baseline | - | - |

## Cost and latency (whole eval run)

- LLM calls: 6 (fallbacks used: 6, cache hits: 0)
- Average LLM latency: 0 ms; estimated cost $0.0000
- Tool calls: 12 (errors 0)
