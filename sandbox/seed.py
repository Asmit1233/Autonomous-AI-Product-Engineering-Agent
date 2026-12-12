"""Build the sandbox's database and log file with deterministic sample data.

SANDBOX ONLY. This is a small, fake collection-management system used to
demonstrate bug investigation. Nothing here touches a real system.

Run:  python sandbox/seed.py <target_dir>
Creates <target_dir>/data/sandbox.db and <target_dir>/logs/app.log
"""
import json
import os
import random
import sqlite3
import sys

MONTH = "2026-12"
PREV_MONTH = "2026-11"

SCHEMA = """
CREATE TABLE agents   (id TEXT PRIMARY KEY, name TEXT, team TEXT);
CREATE TABLE accounts (id TEXT PRIMARY KEY, customer_name TEXT, agent_id TEXT,
                       status TEXT CHECK (status IN ('ACTIVE','CLOSED','WRITTEN_OFF','SETTLED')),
                       emi_due REAL, settlement_amount REAL);
CREATE TABLE payments (id TEXT PRIMARY KEY, account_id TEXT, agent_id TEXT, amount REAL,
                       status TEXT CHECK (status IN ('SUCCESS','FAILED','REVERSED','PENDING')),
                       paid_at TEXT, channel TEXT);
-- Finance's source of truth: one ledger entry per settled (successful) payment.
CREATE TABLE ledger_entries (payment_id TEXT PRIMARY KEY, amount REAL, posted_at TEXT);
-- Finance MIS: the officially reported recovery rate per month.
CREATE TABLE finance_mis (month TEXT PRIMARY KEY, recovery_rate REAL, definition TEXT);
CREATE TABLE calls (id TEXT PRIMARY KEY, agent_id TEXT, account_id TEXT,
                    attempted_at_local TEXT, result TEXT, block_reason TEXT);
"""


def build(target_dir: str) -> dict:
    rnd = random.Random(42)
    os.makedirs(os.path.join(target_dir, "data"), exist_ok=True)
    os.makedirs(os.path.join(target_dir, "logs"), exist_ok=True)
    db_path = os.path.join(target_dir, "data", "sandbox.db")
    if os.path.exists(db_path):
        os.remove(db_path)
    conn = sqlite3.connect(db_path)
    conn.executescript(SCHEMA)
    log_lines = []

    agents = [("A-101", "Kavya", "North"), ("A-102", "Rohan", "North"),
              ("A-103", "Sneha", "South"), ("A-104", "Imran", "South")]
    conn.executemany("INSERT INTO agents VALUES (?,?,?)", agents)

    statuses = ["ACTIVE"] * 28 + ["WRITTEN_OFF"] * 6 + ["SETTLED"] * 4 + ["CLOSED"] * 2
    accounts = []
    for i, st in enumerate(statuses):
        acc_id = f"ACC-{1000 + i}"
        agent = agents[i % len(agents)][0]
        emi = float(rnd.choice([4500, 6000, 7500, 9000, 12000]))
        settle = round(emi * 0.6, 2) if st == "SETTLED" else None
        accounts.append((acc_id, f"Customer {i + 1}", agent, st, emi, settle))
    conn.executemany("INSERT INTO accounts VALUES (?,?,?,?,?,?)", accounts)

    payments = []
    pid = 5000
    for month in (PREV_MONTH, MONTH):
        for acc in accounts:
            acc_id, _, agent, st, emi, _ = acc
            if st == "CLOSED" or rnd.random() < 0.3:
                continue
            day = rnd.randint(1, 12 if month == MONTH else 28)
            hour, minute = rnd.randint(3, 16), rnd.randint(0, 59)
            amount = float(rnd.choice([emi, emi / 2, emi])) if st != "WRITTEN_OFF" else float(rnd.choice([1000, 1500, 2000]))
            status = rnd.choices(["SUCCESS", "FAILED", "REVERSED", "PENDING"], [80, 9, 7, 4])[0]
            pid += 1
            paid_at = f"{month}-{day:02d}T{hour:02d}:{minute:02d}:00Z"
            payments.append((f"PAY-{pid}", acc_id, agent, amount, status, paid_at, rnd.choice(["UPI", "NACH", "CASH"])))
    conn.executemany("INSERT INTO payments VALUES (?,?,?,?,?,?,?)", payments)

    # Finance ledger only contains successful payments.
    conn.executemany("INSERT INTO ledger_entries VALUES (?,?,?)",
                     [(p[0], p[3], p[5]) for p in payments if p[4] == "SUCCESS"])

    # Finance MIS recovery rate. Official definition (owned by finance):
    # successful collections / EMI due of accounts that are neither CLOSED nor WRITTEN_OFF.
    for month in (PREV_MONTH, MONTH):
        collected = sum(p[3] for p in payments if p[4] == "SUCCESS" and p[5].startswith(month))
        due = sum(a[4] for a in accounts if a[3] not in ("CLOSED", "WRITTEN_OFF"))
        conn.execute("INSERT INTO finance_mis VALUES (?,?,?)",
                     (month, round(collected / due, 4),
                      "successful collections / EMI due excluding CLOSED and WRITTEN_OFF accounts"))

    # Dialer call attempts: blocked outside the 08:00-19:00 window.
    cid = 9000
    for d in range(1, 13):
        for hour in (9, 11, 14, 17, 18, 19, 20):
            cid += 1
            agent = agents[cid % 4][0]
            acc = accounts[cid % len(accounts)][0]
            ts = f"{MONTH}-{d:02d}T{hour:02d}:{rnd.randint(0, 59):02d}:00+05:30"
            if hour >= 19:
                conn.execute("INSERT INTO calls VALUES (?,?,?,?,?,?)",
                             (f"CALL-{cid}", agent, acc, ts, "BLOCKED", "OUTSIDE_CALLING_WINDOW"))
                log_lines.append(f"{ts} WARN dialer CALL_BLOCKED agent={agent} account={acc} "
                                 f"reason=OUTSIDE_CALLING_WINDOW window=08:00-19:00 policy=RBI-FPC-RECOVERY-2022")
            else:
                conn.execute("INSERT INTO calls VALUES (?,?,?,?,?,?)",
                             (f"CALL-{cid}", agent, acc, ts, rnd.choice(["CONNECTED", "NO_ANSWER", "PTP"]), None))

    # Payment gateway webhooks.
    for p in payments:
        if p[4] == "REVERSED":
            log_lines.append(f"{p[5]} INFO payments payment_reversed payment_id={p[0]} amount={p[3]} reason=CHARGEBACK")
        elif p[4] == "FAILED":
            log_lines.append(f"{p[5]} INFO payments payment_failed payment_id={p[0]} amount={p[3]} reason=INSUFFICIENT_FUNDS")
        elif p[4] == "PENDING":
            log_lines.append(f"{p[5]} INFO payments payment_pending payment_id={p[0]} amount={p[3]}")
    log_lines.append(f"{MONTH}-12T04:10:00Z INFO dashboard GET /api/dashboard?month={MONTH} 200 12ms")
    log_lines.append(f"{MONTH}-12T04:11:00Z WARN finance reconciliation_mismatch source=dashboard "
                     f"metric=total_collected month={MONTH} note='dashboard total above ledger'")
    log_lines.sort()
    with open(os.path.join(target_dir, "logs", "app.log"), "w") as f:
        f.write("\n".join(log_lines) + "\n")

    conn.commit()
    conn.close()
    return {"accounts": len(accounts), "payments": len(payments)}


if __name__ == "__main__":
    print(json.dumps(build(sys.argv[1] if len(sys.argv) > 1 else os.path.dirname(os.path.abspath(__file__)))))
