"""Small in-memory databases for tests (independent of the seeded sample data)."""
import sqlite3

from seed import SCHEMA

ACCOUNTS = [
    ("ACC-1", "C1", "A-101", "ACTIVE", 10000.0, None),
    ("ACC-2", "C2", "A-102", "ACTIVE", 8000.0, None),
    ("ACC-3", "C3", "A-101", "WRITTEN_OFF", 6000.0, None),
    ("ACC-4", "C4", "A-102", "SETTLED", 5000.0, 3000.0),
    ("ACC-5", "C5", "A-101", "CLOSED", 4000.0, None),
]

PAYMENTS = [
    ("P-1", "ACC-1", "A-101", 10000.0, "SUCCESS", "2026-12-02T05:00:00Z", "UPI"),
    ("P-2", "ACC-2", "A-102", 4000.0, "SUCCESS", "2026-12-03T05:00:00Z", "UPI"),
    ("P-3", "ACC-2", "A-102", 4000.0, "FAILED", "2026-12-04T05:00:00Z", "NACH"),
    ("P-4", "ACC-3", "A-101", 1500.0, "SUCCESS", "2026-12-05T05:00:00Z", "CASH"),
    ("P-5", "ACC-4", "A-102", 3000.0, "REVERSED", "2026-12-06T05:00:00Z", "UPI"),
    ("P-6", "ACC-1", "A-101", 2500.0, "PENDING", "2026-12-07T05:00:00Z", "UPI"),
    ("P-7", "ACC-1", "A-101", 9999.0, "SUCCESS", "2026-11-28T05:00:00Z", "UPI"),
]


def make_db(accounts=ACCOUNTS, payments=PAYMENTS):
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    conn.executemany("INSERT INTO accounts VALUES (?,?,?,?,?,?)", accounts)
    conn.executemany("INSERT INTO payments VALUES (?,?,?,?,?,?,?)", payments)
    conn.executemany("INSERT INTO ledger_entries VALUES (?,?,?)",
                     [(p[0], p[3], p[5]) for p in payments if p[4] == "SUCCESS"])
    for month in ("2026-11", "2026-12"):
        collected = sum(p[3] for p in payments if p[4] == "SUCCESS" and p[5].startswith(month))
        due = sum(a[4] for a in accounts if a[3] not in ("CLOSED", "WRITTEN_OFF"))
        conn.execute("INSERT INTO finance_mis VALUES (?,?,?)", (month, round(collected / due, 4), "official"))
    return conn


def ledger_total(conn, month):
    return round(conn.execute("SELECT COALESCE(SUM(amount),0) FROM ledger_entries "
                              "WHERE substr(posted_at,1,7)=?", (month,)).fetchone()[0], 2)


def mis_recovery_rate(conn, month):
    return conn.execute("SELECT recovery_rate FROM finance_mis WHERE month=?", (month,)).fetchone()[0]
