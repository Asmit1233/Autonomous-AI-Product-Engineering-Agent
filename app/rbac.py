"""Role-based access control. The AI proposes; this module decides who may do what.

Every human action goes through `require(user, permission)` in the API layer, and
every agent tool call goes through `agent_can(permission)` in agent/tools.py.
"""
from fastapi import HTTPException

USERS = [
    ("asha", "Asha (collections agent)", "requester"),
    ("ravi", "Ravi (operations manager)", "ops_manager"),
    ("priya", "Priya (product owner)", "product_owner"),
    ("dev", "Dev (engineer)", "engineer"),
    ("meera", "Meera (compliance officer)", "compliance_officer"),
    ("admin", "Admin", "admin"),
]

ROLE_PERMISSIONS = {
    "requester": {"create_issue", "message", "add_input", "confirm_resolution"},
    "ops_manager": {"create_issue", "message", "add_input", "confirm_resolution"},
    "product_owner": {"create_issue", "message", "add_input", "approve_prd", "resolve_conflict",
                      "override_classification", "update_ticket", "confirm_resolution"},
    "engineer": {"create_issue", "message", "add_input", "approve_pr", "override_classification",
                 "update_ticket", "confirm_resolution"},
    "compliance_officer": {"create_issue", "message", "add_input", "approve_config_change",
                           "confirm_resolution"},
    "admin": {"manage_faults", "reset_demo", "create_issue", "message"},
}

# What the AI agent itself may do. Note what is missing: merging, changing
# configuration, writing protected files, writing any database.
AGENT_PERMISSIONS = {"read_logs", "read_source", "query_db_readonly", "call_api", "search_knowledge",
                     "create_workspace", "write_workspace", "run_tests", "open_pr", "request_approval"}

APPROVAL_ROLE = {"merge_pr": "engineer", "prd": "product_owner", "conflict": "product_owner",
                 "config_change": "compliance_officer"}


def get_user(user_id):
    from app import db
    user = db.fetch_one("SELECT * FROM users WHERE id = ?", (user_id,))
    if not user:
        raise HTTPException(401, f"Unknown user '{user_id}'. Pick a user in the top bar.")
    return user


def can(user, permission):
    return permission in ROLE_PERMISSIONS.get(user["role"], set())


def require(user, permission):
    if not can(user, permission):
        from app import audit
        audit.log(None, user["id"], "permission_denied", {"permission": permission, "role": user["role"]})
        raise HTTPException(403, f"{user['name']} ({user['role']}) is not allowed to {permission.replace('_', ' ')}.")


def agent_can(permission):
    return permission in AGENT_PERMISSIONS
