"""Unit tests for the platform's safety rails. Run: pytest -q tests"""
import os
import sys
import tempfile

import pytest

os.environ.setdefault("RUNTIME_DIR", tempfile.mkdtemp(prefix="agent-tests-"))
os.environ["LLM_PROVIDER"] = "none"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "scripts"))

from app import rbac  # noqa: E402
from app.agent import tools  # noqa: E402
from scenarios import Session, make_client, scenario_3, scenario_5  # noqa: E402


@pytest.fixture(scope="module")
def client():
    return make_client()


def test_agent_cannot_merge_or_change_config():
    for perm in ("approve_pr", "merge_pr", "write_config", "write_protected", "approve_prd"):
        assert not rbac.agent_can(perm)


def test_only_engineer_can_merge(client):
    assert rbac.can(rbac.get_user("dev"), "approve_pr")
    assert not rbac.can(rbac.get_user("asha"), "approve_pr")


def test_query_db_is_read_only(client):
    with pytest.raises(Exception):
        tools.query_db(None, "DELETE FROM payments")
    with pytest.raises(Exception):
        tools.query_db(None, "SELECT 1; DROP TABLE payments")
    assert tools.query_db(None, "SELECT COUNT(*) n FROM payments")


def test_protected_file_write_is_denied(client):
    ws = tools.create_workspace(999, 1)
    with pytest.raises(tools.ToolDenied):
        tools.write_file(999, ws, "collections_app/dashboard/metric_definitions.py", "x = 1\n")
    with pytest.raises(tools.ToolDenied):
        tools.write_file(999, ws, "config.json", "{}")


def test_requester_cannot_approve_their_own_fix(client):
    s = Session(client)
    i = s.new("asha", "The total collected on the dashboard doesn't match the finance ledger since December 1.")
    approval = s.approval(i, "merge_pr")
    r = client.post(f"/api/approvals/{approval['id']}/decision", headers={"X-User": "asha"}, json={"approve": True})
    assert r.status_code == 403


def test_calling_window_is_reclassified_not_fixed(client):
    s = Session(client)
    d = s.detail(scenario_3(s))
    assert d["issue"]["classification"] == "configuration"
    assert not d["fix_attempts"]


def test_failed_fix_escalates_without_touching_protected_code(client):
    s = Session(client)
    d = s.detail(scenario_5(s))
    assert d["issue"]["status"] == "ESCALATED"
    assert not d["pull_requests"]
    main = os.path.join(os.environ["RUNTIME_DIR"], "sandbox_main", "collections_app", "dashboard", "metric_definitions.py")
    assert '!= "CLOSED"' in open(main).read()
