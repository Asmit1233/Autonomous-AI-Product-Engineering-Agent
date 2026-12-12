"""The agent's authorised tools. Each one checks the agent's permission and is recorded.

All tools act on the SANDBOX only (runtime/sandbox_main). Code changes are only ever written
into a throwaway workspace copy ("branch"); merging into sandbox_main is a human action.
"""
import ast
import difflib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys

from app import audit, db, llm
from app.rbac import agent_can

PRISTINE = os.path.join(db.ROOT, "sandbox")
MAIN = os.path.join(db.RUNTIME_DIR, "sandbox_main")
WORKSPACES = os.path.join(db.RUNTIME_DIR, "workspaces")


class ToolDenied(Exception):
    pass


def manifest():
    with open(os.path.join(PRISTINE, "manifest.json")) as f:
        return json.load(f)


def ensure_sandbox(reset=False):
    """Create the runnable sandbox copy (code + seeded data + logs)."""
    if reset and os.path.exists(MAIN):
        shutil.rmtree(MAIN)
    if reset and os.path.exists(WORKSPACES):
        shutil.rmtree(WORKSPACES)
    if not os.path.exists(os.path.join(MAIN, "data", "sandbox.db")):
        shutil.copytree(PRISTINE, MAIN, dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns("__pycache__", ".pytest_cache"))
        sys.path.insert(0, PRISTINE)
        import seed  # sandbox/seed.py
        seed.build(MAIN)
        sys.path.remove(PRISTINE)


def _check(permission):
    if not agent_can(permission):
        raise ToolDenied(f"agent lacks permission '{permission}'")


# ---------- read-only investigation tools ----------

def search_logs(issue_id, keywords, limit=200):
    _check("read_logs")
    with audit.timed_tool(issue_id, "search_logs", {"keywords": keywords}) as rec:
        if llm.fault_on("logs_unavailable"):
            raise RuntimeError("log store unavailable (injected fault)")
        with open(os.path.join(MAIN, "logs", "app.log")) as f:
            lines = [l.rstrip() for l in f if any(k.lower() in l.lower() for k in keywords)]
        rec["summary"] = f"{len(lines)} matching lines"
        return lines[:limit]


def call_api(issue_id, endpoint, params):
    _check("call_api")
    with audit.timed_tool(issue_id, "call_api", {"endpoint": endpoint, "params": params}) as rec:
        out = subprocess.run([sys.executable, "-m", "collections_app.cli", endpoint, json.dumps(params)],
                             cwd=MAIN, capture_output=True, text=True, timeout=30,
                             env=dict(os.environ, PYTHONPATH=MAIN))
        if out.returncode != 0:
            raise RuntimeError(out.stderr.strip().splitlines()[-1] if out.stderr else "api error")
        result = json.loads(out.stdout)
        rec["summary"] = json.dumps(result)[:300]
        return result


def query_db(issue_id, sql, params=()):
    """Read-only SQL against the sandbox database (enforced twice: SELECT-only and a read-only connection)."""
    _check("query_db_readonly")
    if not re.match(r"^\s*select\b", sql, re.I) or ";" in sql.strip().rstrip(";"):
        raise ToolDenied("only single SELECT statements are allowed")
    with audit.timed_tool(issue_id, "query_db", {"sql": sql, "params": list(params)}) as rec:
        conn = sqlite3.connect(f"file:{os.path.join(MAIN, 'data', 'sandbox.db')}?mode=ro", uri=True)
        rows = conn.execute(sql, params).fetchall()
        conn.close()
        rec["summary"] = str(rows)[:300]
        return rows


def read_source(issue_id, path, function=None, root=MAIN):
    _check("read_source")
    with audit.timed_tool(issue_id, "read_source", {"path": path, "function": function}) as rec:
        full = os.path.normpath(os.path.join(root, path))
        if not full.startswith(root):
            raise ToolDenied("path outside sandbox")
        with open(full) as f:
            text = f.read()
        if function:
            text = function_source(text, function)
        rec["summary"] = f"{len(text)} chars"
        return text


def function_source(text, function):
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, ast.FunctionDef) and node.name == function:
            return "\n".join(text.splitlines()[node.lineno - 1: node.end_lineno])
    raise KeyError(f"function {function} not found")


def grep_source(issue_id, pattern):
    _check("read_source")
    with audit.timed_tool(issue_id, "grep_source", {"pattern": pattern}) as rec:
        hits = []
        for base, _, files in os.walk(os.path.join(MAIN, "collections_app")):
            for name in files:
                if name.endswith(".py"):
                    path = os.path.join(base, name)
                    with open(path) as f:
                        for no, line in enumerate(f, 1):
                            if re.search(pattern, line):
                                hits.append(f"{os.path.relpath(path, MAIN)}:{no}: {line.strip()}")
        rec["summary"] = f"{len(hits)} hits"
        return hits


def read_config(issue_id, key):
    _check("read_source")
    with audit.timed_tool(issue_id, "read_config", {"key": key}) as rec:
        with open(os.path.join(MAIN, "config.json")) as f:
            value = json.load(f)[key]
        rec["summary"] = json.dumps(value)
        return value


# ---------- change tools (workspace only) ----------

def create_workspace(issue_id, attempt):
    _check("create_workspace")
    path = os.path.join(WORKSPACES, f"issue-{issue_id}", f"attempt-{attempt}")
    with audit.timed_tool(issue_id, "create_workspace", {"path": os.path.relpath(path, db.ROOT)}):
        if os.path.exists(path):
            shutil.rmtree(path)
        shutil.copytree(MAIN, path, ignore=shutil.ignore_patterns("data", "logs", "__pycache__", ".pytest_cache"))
        return path


def is_protected(relpath):
    return relpath in manifest()["protected_paths"]


def write_file(issue_id, workspace, relpath, content):
    _check("write_workspace")
    if is_protected(relpath):
        audit.log(issue_id, "agent", "write_blocked", {"file": relpath, "owner": manifest()["protected_paths"][relpath]})
        raise ToolDenied(f"{relpath} is protected ({manifest()['protected_paths'][relpath]})")
    full = os.path.normpath(os.path.join(workspace, relpath))
    if not full.startswith(WORKSPACES):
        raise ToolDenied("agent may only write inside a workspace")
    with audit.timed_tool(issue_id, "write_file", {"file": relpath}):
        with open(full, "w") as f:
            f.write(content)


def run_tests(issue_id, workspace):
    """Run the sandbox test suite in a workspace. Retries once on an infrastructure error."""
    _check("run_tests")
    for attempt in (1, 2):
        with audit.timed_tool(issue_id, "run_tests", {"workspace": os.path.relpath(workspace, db.ROOT),
                                                      "attempt": attempt}) as rec:
            if llm.fault_on("test_infra_flaky") and attempt == 1:
                rec["ok"] = False
                rec["summary"] = "infrastructure error: test runner crashed (injected fault)"
                infra_error = True
            else:
                infra_error = False
                out = subprocess.run([sys.executable] + manifest()["test_command"], cwd=workspace,
                                     capture_output=True, text=True, timeout=120,
                                     env=dict(os.environ, PYTHONPATH=workspace))
                output = (out.stdout + out.stderr)[-4000:]
                failed = re.findall(r"^FAILED (\S+)", out.stdout, re.M)
                rec["summary"] = f"exit={out.returncode} failed={failed}"
        if infra_error:
            audit.log(issue_id, "agent", "retry", {"step": "run_tests", "reason": "test infrastructure error"})
            continue
        return {"passed": out.returncode == 0, "failed_tests": failed, "output": output}
    return {"passed": False, "failed_tests": [], "output": "test infrastructure failed twice", "infra_error": True}


def unified_diff(relpath, before, after):
    return "".join(difflib.unified_diff(before.splitlines(True), after.splitlines(True),
                                        fromfile=f"a/{relpath}", tofile=f"b/{relpath}"))
