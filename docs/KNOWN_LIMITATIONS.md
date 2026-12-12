# Known limitations

**Simulated, by design**
- The system under investigation is a sandbox. PRs, tickets, approvals and follow-up "reminders" are records in this app's database, not GitHub, Jira, email or Slack.
- Authentication is a user picker (`X-User` header). Roles are enforced, but anyone can pick any user. Real deployment needs SSO.

**Agent capability**
- The investigator proves root causes for metrics that have an independent reference and a filter-style bug (wrong status set). Other bug shapes (wrong join, timezone, rounding) are investigated and summarised but end as "inconclusive", with the evidence gathered so far, for a person to pick up.
- Patches are template-based (add a WHERE condition, change a status filter), not free-form code generation. That keeps them safe and explainable but limits what can be fixed automatically.
- When the requester doesn't know which number is wrong, the agent checks every metric but fixes one per request; a second discrepancy it finds needs its own request.
- Clarification uses fixed fact types per request type. Requests outside those patterns get generic questions.

**Evaluation**
- The committed results were produced in fallback mode (no API key was available while building). The OpenAI path is implemented with validation and fallback, but its quality has not been measured here; run `python evals/run_evals.py` with a key.
- The eval cases were written alongside the rules, so 100% shows the designed behaviour works, not how it generalises. A held-out set written by someone else is the next step.

**Engineering**
- SQLite and a single process: fine for a demo, not for concurrent users.
- Follow-ups run when triggered (`/api/followups/run` or the Admin tab), not on a scheduler.
- Knowledge search is TF-IDF; synonyms and paraphrases are missed that embeddings would catch.
- The UI was checked through its API and a JavaScript syntax check, but not yet in a real browser. Click through it once before recording.
