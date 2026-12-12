# Decision log

Each entry: what was considered, what was rejected and why, what was chosen and why.
The constraint behind most choices: about 8 hours to build, and every part has to be explainable in an interview.

### 1. Scope: one vertical slice first
- **Considered:** build every capability (A–F) to the same depth; or one complete path first.
- **Rejected:** breadth first. Six half-working features demo worse than one path that works end to end.
- **Chosen:** submit → clarify → classify → investigate → test → approval → verify, then PRD and conflicts on top.

### 2. Single orchestrator, not multi-agent
- **Considered:** LangGraph / CrewAI style agents (a "PM agent", "debug agent", "reviewer agent") talking to each other.
- **Rejected:** harder to debug, non-deterministic hand-offs, extra LLM cost, and nothing in the scenarios needs agents negotiating.
- **Chosen:** one explicit state machine (`orchestrator.py`) calling focused modules. Every transition is a line of code you can point to.

### 3. The LLM proposes, code decides
- **Considered:** let the LLM pick the root cause and decide when a fix is good enough.
- **Rejected:** a confident wrong answer would ship a wrong fix; the assignment explicitly forbids unauthorised changes.
- **Chosen:** the LLM handles language (extracting facts, phrasing questions, classifying, writing PRDs). Root causes must pass the evidence gate (#6); fixes must pass tests; merges need a human; permissions are enforced in the API.

### 4. Deterministic fallback for every LLM step
- **Considered:** require an API key; or mock the LLM only in tests.
- **Rejected:** a demo or eval that dies when the key or network fails is a bad demo, and the assignment asks for failure recovery.
- **Chosen:** each `llm.run` call carries a rule-based function returning the same shape. Used when there is no key, on errors or timeouts, and when the model's JSON fails validation twice. It is logged every time, so it's visible, not hidden.

### 5. Provider: OpenAI by default, pluggable
- **Chosen:** OpenAI (`gpt-4.1-mini` for small steps, `gpt-4.1` for PRDs) because that is the key available. Anthropic and Gemini sit behind the same interface; switch with `LLM_PROVIDER`.

### 6. Evidence gate for root causes
- **Considered:** ask the LLM to read logs and code and state a cause; or keyword-match logs.
- **Rejected:** neither proves anything. A plausible story is not a root cause.
- **Chosen:** the investigator enumerates which statuses the dashboard is including, and accepts a cause only if one filter change reproduces the reference figure exactly (e.g. SUCCESS-only = 72,250 = ledger). Logs, source and business rules then corroborate it. Confidence drops when sources are missing (e.g. logs down).

### 7. Integration manifest instead of hard-coding the sandbox
- **Considered:** hard-code "dashboard total vs ledger" in the agent.
- **Rejected:** that would be a scripted demo, not an agent.
- **Chosen:** `sandbox/manifest.json` describes metrics, their independent references, how to probe them, the code sites that compute them, protected paths and the test command. Pointing the agent at a different system means writing a new manifest, not new agent code.

### 8. Isolated workspaces and protected paths
- **Considered:** edit the sandbox in place and revert on failure.
- **Rejected:** a crash mid-edit leaves a broken system; no clean audit of what was tried.
- **Chosen:** each attempt gets its own copy; diffs and test output are stored per attempt; protected files are refused by the write tool (so even a misbehaving prompt can't change them); merge happens only after engineer approval.

### 9. Retry or escalate after a failed fix
- **Chosen:** classify the failure (wrong hypothesis vs side effect vs flaky infrastructure). Flaky infra → rerun. Side effect → look for a narrower code site. No permitted site left, or 3 attempts used → escalate with a ticket holding the evidence, every attempt and a suggested patch. This is scenario 5.

### 10. Stack: FastAPI + SQLite + plain JavaScript (instead of React + PostgreSQL)
- **Considered:** the roadmap's React + FastAPI + PostgreSQL.
- **Rejected:** React needs a Node build; Postgres needs a server. Both add setup risk for whoever runs the demo and cost build time.
- **Chosen:** SQLite (one file, zero setup, same SQL) and a no-build UI. The data layer is a thin helper, so moving to Postgres is a driver change.

### 11. Knowledge: TF-IDF, not a vector database
- **Considered:** embeddings + a vector DB.
- **Rejected:** extra service, extra API cost, and for a few dozen documents TF-IDF is good enough and fully explainable.
- **Chosen:** TF-IDF cosine similarity for duplicates (≥0.5), past bugs (≥0.3), business rules and human corrections. Embeddings are the obvious upgrade.

### 12. Requirements as rows, PRDs as versions
- **Considered:** one PRD document edited in place.
- **Rejected:** agreed decisions get lost when the text is regenerated, which the assignment calls out.
- **Chosen:** each requirement is a row with its stakeholder, topic and stance. New input with a different stance on the same topic opens a conflict instead of overwriting. Only the product owner can resolve it. Every change saves a new PRD version with a decision log; rejected requirements stay, marked rejected.

### 13. Clarification by required facts, not free chat
- **Considered:** let the LLM decide what to ask each turn.
- **Rejected:** tends to re-ask, ask too much, or stop too early.
- **Chosen:** each request type has required facts. The agent asks only for missing ones, at most 3 per round and 3 rounds, records "I don't know" as an answer so it never asks again, and looks up what it can (e.g. the default month) instead of asking.

### 14. Learning from people
- **Chosen:** a human classification override is stored as a correction and checked first next time; a rejected PR's comment becomes feedback; closed bugs and approved PRDs go into the knowledge base. No model training (out of scope, and the roadmap says avoid it).
