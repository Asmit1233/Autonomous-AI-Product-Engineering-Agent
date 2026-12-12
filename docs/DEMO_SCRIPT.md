# Demo script

Start fresh: `uvicorn app.main:app --port 8000`, open http://localhost:8000, Admin tab → **Reset demo**.
Switch users with the picker in the top right. The right-hand panel shows evidence, attempts, PRs, PRD
versions, tickets and the audit trail for the selected request. Buttons **1 2 3 5** on the Requests tab
prefill the opening messages.

Suggested order: 1, 3, 5, 2, 4 (scenario 4 builds on scenario 2's PRD). About 2–3 minutes each.

---

## Scenario 1: ambiguous dashboard bug (as Asha)

1. New request: `The collection dashboard is showing incorrect numbers.`
   - Point out: labelled **bug** with its reason; asks which number, compared with what, since when.
2. Reply: `The total collected for December is much higher than what finance shows in the ledger. It started this month I think.`
   - Point out the evidence list: dashboard 109,250 vs ledger 72,250; DB breakdown by payment status;
     "counting only SUCCESS gives exactly 72,250"; the code line with no status filter; business rule BR-2.
   - Fix attempt 1: diff, the regression test it wrote from the evidence, all tests pass. PR #1 opened.
3. Still as Asha, open the approval and click **Approve** → refused (only engineers can merge).
4. Switch to **Dev** → Approve the PR. The agent merges, re-reads the dashboard and confirms it now matches the ledger.
5. Switch to **Asha** → `Yes, it matches the ledger now. Thanks!` → closed, added to the knowledge base.

## Scenario 3: wrong first classification (as Asha)

1. `The system is not allowing agents to call customers after 7 PM. Please fix this.`
   - Labelled bug, with configuration noted as a possibility.
2. `All agents. It has never worked after 7 PM as far as I know. The screen says 'Call blocked: outside calling window'.`
   - Evidence: every block is at or after 19:00, none inside the window; config says 08:00–19:00 under RBI-FPC-RECOVERY-2022;
     a call at 18:59 is allowed. Classification history shows **bug → configuration**. No code fix attempted.
3. `But we need it for customers who ask us to call them after work.` → a change request goes to compliance.
4. Switch to **Meera** → Reject with `The regulatory window applies even when customers ask; offer a callback before 7 PM instead.`

## Scenario 5: the fix fails tests (as Ravi)

1. `The recovery rate on the dashboard looks wrong.`
2. `It shows about 26% for December but the finance MIS report says around 31%. It has been like this since the start of the month.`
   - Root cause: written-off accounts are counted in the denominator (excluding them gives exactly 30.88%).
   - Attempt 1 changes a shared function: its own regression test passes, but `test_portfolio_summary_keeps_written_off_accounts` fails.
   - The agent explains why (the function has 2 callers), finds the right place is `metric_definitions.py`,
     which finance owns and it may not edit, and **escalates** with a ticket containing the evidence, the failed
     attempt and a suggested patch. Audit shows the blocked write.

## Scenario 2: vague AI request (as Ravi)

1. `We need AI to improve agent productivity.`
   - Labelled **feature**. Asks who, what problem, and whether AI is required or just one option.
2. `I mean our 120 collection calling agents. They spend too much time reading account history before each call and typing notes after the call. AI is not a must, we just want more done per agent.`
3. `We track promises to pay (PTP) per agent per day; it is about 6 today. We want 9 per agent per day within this quarter.`
   - PRD v1: every line says where it came from; assumptions marked "needs validation"; alternatives include a non-AI option;
     open questions listed instead of invented answers.
4. Switch to **Priya** → Approve the PRD → tickets created, status In delivery.

## Scenario 4: conflicting stakeholders (same request as scenario 2)

1. As **Ravi**, use **Add as requirement**: `Call notes should be saved to the CRM automatically, without the agent reviewing them.`
   - Conflict opened against the agreed requirement that agents review AI notes. Both are kept. New PRD version.
2. As **Meera**, add: `Agents must review every AI-written note before it is saved, because notes become part of the customer record.`
   - Recorded as supporting the existing requirement.
3. As **Ravi**, try **Keep this** on the conflict → refused.
4. As **Priya**, click **Keep this** on Meera's requirement with a reason → new PRD version with the decision;
   Ravi's requirement stays, marked rejected.

## Optional: failure recovery (Admin tab)

- Turn on **logs_unavailable**, run scenario 1 again with
  `The total collected on the dashboard doesn't match the finance ledger since December 1.`
  It still finds the cause from the DB and source, at lower confidence; the failed tool call is in the audit.
- **test_infra_flaky**: the test run fails once for infrastructure reasons; the agent retries instead of blaming the fix.
- **llm_down**: every LLM call falls back to rules (see Observability).
