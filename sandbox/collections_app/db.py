import os
import sqlite3

APP_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def connect(path=None):
    """Open the sandbox database (rows behave like dicts)."""
    conn = sqlite3.connect(path or os.path.join(APP_ROOT, "data", "sandbox.db"))
    conn.row_factory = sqlite3.Row
    return conn
