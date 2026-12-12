"""Platform database (SQLite). Holds all workflow state, so a restart resumes where it left off.

Every JSON-ish column is stored as TEXT and decoded by `row_to_dict`.
"""
import json
import os
import sqlite3
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RUNTIME_DIR = os.environ.get("RUNTIME_DIR", os.path.join(ROOT, "runtime"))
DB_PATH = os.path.join(RUNTIME_DIR, "platform.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (id TEXT PRIMARY KEY, name TEXT, role TEXT);

CREATE TABLE IF NOT EXISTS issues (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  title TEXT, description TEXT, requester_id TEXT,
  status TEXT, classification TEXT, classification_reason TEXT, confidence REAL,
  classification_history TEXT DEFAULT '[]',
  facts TEXT DEFAULT '{}',          -- what the agent knows: slot -> {value, source}
  asked TEXT DEFAULT '[]',          -- slots already asked about (never ask twice)
  question_rounds INTEGER DEFAULT 0,
  duplicate_of INTEGER, owner_role TEXT,
  created_at TEXT, updated_at TEXT);

CREATE TABLE IF NOT EXISTS messages (
  id INTEGER PRIMARY KEY AUTOINCREMENT, issue_id INTEGER, author TEXT, content TEXT,
  kind TEXT DEFAULT 'chat', created_at TEXT);

CREATE TABLE IF NOT EXISTS audit_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT, issue_id INTEGER, actor TEXT, action TEXT,
  detail TEXT, created_at TEXT);

CREATE TABLE IF NOT EXISTS tool_calls (
  id INTEGER PRIMARY KEY AUTOINCREMENT, issue_id INTEGER, tool TEXT, args TEXT,
  ok INTEGER, result_summary TEXT, duration_ms INTEGER, created_at TEXT);

CREATE TABLE IF NOT EXISTS llm_calls (
  id INTEGER PRIMARY KEY AUTOINCREMENT, issue_id INTEGER, step TEXT, provider TEXT, model TEXT,
  latency_ms INTEGER, input_tokens INTEGER, output_tokens INTEGER, cost_usd REAL,
  ok INTEGER, fallback_used INTEGER, cached INTEGER DEFAULT 0, error TEXT, created_at TEXT);

CREATE TABLE IF NOT EXISTS llm_cache (key TEXT PRIMARY KEY, response TEXT, created_at TEXT);

CREATE TABLE IF NOT EXISTS investigations (
  id INTEGER PRIMARY KEY AUTOINCREMENT, issue_id INTEGER, evidence TEXT, hypotheses TEXT,
  root_cause TEXT, outcome TEXT, created_at TEXT);

CREATE TABLE IF NOT EXISTS fix_attempts (
  id INTEGER PRIMARY KEY AUTOINCREMENT, issue_id INTEGER, attempt_no INTEGER, hypothesis TEXT,
  file TEXT, diff TEXT, passed INTEGER, test_output TEXT, failed_tests TEXT, analysis TEXT,
  created_at TEXT);

CREATE TABLE IF NOT EXISTS pull_requests (
  id INTEGER PRIMARY KEY AUTOINCREMENT, issue_id INTEGER, title TEXT, branch TEXT, files TEXT,
  diff TEXT, test_summary TEXT, status TEXT, reviewer TEXT, created_at TEXT, decided_at TEXT);

CREATE TABLE IF NOT EXISTS prds (
  id INTEGER PRIMARY KEY AUTOINCREMENT, issue_id INTEGER, version INTEGER, content TEXT,
  status TEXT, change_note TEXT, created_by TEXT, created_at TEXT);

CREATE TABLE IF NOT EXISTS requirements (
  id INTEGER PRIMARY KEY AUTOINCREMENT, issue_id INTEGER, topic TEXT, stance TEXT, statement TEXT,
  stakeholder_id TEXT, status TEXT, decision_id INTEGER, created_at TEXT);

CREATE TABLE IF NOT EXISTS conflicts (
  id INTEGER PRIMARY KEY AUTOINCREMENT, issue_id INTEGER, topic TEXT, requirement_ids TEXT,
  status TEXT, resolved_by TEXT, resolution TEXT, rationale TEXT, created_at TEXT, resolved_at TEXT);

CREATE TABLE IF NOT EXISTS approvals (
  id INTEGER PRIMARY KEY AUTOINCREMENT, issue_id INTEGER, kind TEXT, ref_id INTEGER,
  requested_role TEXT, summary TEXT, status TEXT, decided_by TEXT, comment TEXT,
  created_at TEXT, decided_at TEXT);

CREATE TABLE IF NOT EXISTS tickets (
  id INTEGER PRIMARY KEY AUTOINCREMENT, issue_id INTEGER, title TEXT, detail TEXT,
  owner_role TEXT, status TEXT, blocked_by TEXT, created_at TEXT, updated_at TEXT);

CREATE TABLE IF NOT EXISTS followups (
  id INTEGER PRIMARY KEY AUTOINCREMENT, issue_id INTEGER, to_role TEXT, message TEXT,
  status TEXT, created_at TEXT);

CREATE TABLE IF NOT EXISTS knowledge (
  id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT, title TEXT, body TEXT, tags TEXT,
  source TEXT, created_at TEXT);

CREATE TABLE IF NOT EXISTS faults (name TEXT PRIMARY KEY, enabled INTEGER);
"""

JSON_COLUMNS = {"classification_history", "facts", "asked", "detail", "evidence", "hypotheses",
                "content", "requirement_ids", "files", "args", "failed_tests", "tags", "analysis"}


def now():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def connect():
    os.makedirs(RUNTIME_DIR, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with connect() as conn:
        conn.executescript(SCHEMA)


def row_to_dict(row):
    if row is None:
        return None
    d = dict(row)
    for k, v in d.items():
        if k in JSON_COLUMNS and isinstance(v, str):
            try:
                d[k] = json.loads(v)
            except ValueError:
                pass
    return d


def _encode(v):
    return json.dumps(v) if isinstance(v, (dict, list)) else v


def insert(table, **values):
    cols = ", ".join(values)
    marks = ", ".join("?" for _ in values)
    with connect() as conn:
        cur = conn.execute(f"INSERT INTO {table} ({cols}) VALUES ({marks})",
                           [_encode(v) for v in values.values()])
        return cur.lastrowid


def update(table, row_id, key="id", **values):
    sets = ", ".join(f"{k} = ?" for k in values)
    with connect() as conn:
        conn.execute(f"UPDATE {table} SET {sets} WHERE {key} = ?",
                     [_encode(v) for v in values.values()] + [row_id])


def fetch_one(sql, params=()):
    with connect() as conn:
        return row_to_dict(conn.execute(sql, params).fetchone())


def fetch_all(sql, params=()):
    with connect() as conn:
        return [row_to_dict(r) for r in conn.execute(sql, params).fetchall()]
