"""Knowledge and memory: business rules, product docs, past resolved bugs, PRDs and human corrections.

Retrieval is a plain TF-IDF cosine similarity over words. It is small, explainable and needs
no vector database; see docs/DECISION_LOG.md for why.
"""
import math
import os
import re
from collections import Counter

from app import db

SANDBOX_DIR = os.path.join(db.ROOT, "sandbox")
STOPWORDS = set("""a an the is are was were be been to of in on for and or not no it this that with as at by from
we our us you your they their i me my is isn't aren't can can't cannot please should would could will do does did
showing show shows any all some there here have has had need needs about into than then them so very""".split())


def tokens(text):
    words = re.findall(r"[a-z0-9]+", (text or "").lower())
    return [w[:-1] if w.endswith("s") and len(w) > 3 else w for w in words if w not in STOPWORDS]


def similarity(a, b, idf=None):
    ta, tb = Counter(tokens(a)), Counter(tokens(b))
    if not ta or not tb:
        return 0.0
    w = (lambda t: (idf or {}).get(t, 1.0))
    dot = sum(ta[t] * tb[t] * w(t) ** 2 for t in ta if t in tb)
    na = math.sqrt(sum((c * w(t)) ** 2 for t, c in ta.items()))
    nb = math.sqrt(sum((c * w(t)) ** 2 for t, c in tb.items()))
    return round(dot / (na * nb), 3) if na and nb else 0.0


def _idf(docs):
    n = len(docs) or 1
    df = Counter(t for d in docs for t in set(tokens(d)))
    return {t: math.log(1 + n / c) for t, c in df.items()}


def search(query, kinds=None, limit=3, min_score=0.15):
    rows = db.fetch_all("SELECT * FROM knowledge")
    if kinds:
        rows = [r for r in rows if r["kind"] in kinds]
    idf = _idf([r["title"] + " " + r["body"] for r in rows])
    scored = [(similarity(query, r["title"] + " " + r["body"], idf), r) for r in rows]
    scored = [(s, r) for s, r in scored if s >= min_score]
    scored.sort(key=lambda x: -x[0])
    return [dict(r, score=s) for s, r in scored[:limit]]


def find_similar_issues(text, exclude_id=None, min_score=0.5):
    """Possible duplicates among existing issues (open or closed)."""
    rows = db.fetch_all("SELECT id, title, description, status, classification FROM issues")
    rows = [r for r in rows if r["id"] != exclude_id]
    idf = _idf([r["description"] for r in rows] + [text])
    out = [dict(r, score=similarity(text, r["description"], idf)) for r in rows]
    return sorted([r for r in out if r["score"] >= min_score], key=lambda r: -r["score"])


def add(kind, title, body, tags=None, source="agent"):
    return db.insert("knowledge", kind=kind, title=title, body=body, tags=tags or [],
                     source=source, created_at=db.now())


def seed():
    """Load sandbox docs and a few historical cases. Runs once on an empty database."""
    if db.fetch_one("SELECT COUNT(*) n FROM knowledge")["n"]:
        return
    for fname, kind in (("business_rules.md", "business_rule"), ("capabilities.md", "product_doc")):
        with open(os.path.join(SANDBOX_DIR, "docs", fname)) as f:
            for line in f:
                line = line.strip()
                if line.startswith("- "):
                    body = line[2:]
                    title = body.split(":")[0][:80]
                    add(kind, title, body, source=f"sandbox/docs/{fname}")
    history = [
        ("resolved_bug", "WhatsApp payment reminders not delivered",
         "Customers stopped receiving WhatsApp payment reminders. Root cause: the reminder template was rejected "
         "by WhatsApp after a wording change, so the scheduled job failed silently. Fix: re-submitted the template "
         "for approval and added an alert on template status. Resolved in 2026-10."),
        ("resolved_bug", "Dialer slow during morning peak",
         "Dialer took 8-10 seconds to connect between 9 and 10 AM. Root cause: missing index on calls.account_id. "
         "Fix: added index; median connect time back to 2 seconds. Resolved in 2026-09."),
        ("prd", "PRD: Monthly agent performance report",
         "Approved PRD for the monthly agent performance report (view in browser). Download/export was explicitly "
         "deferred to a later phase."),
    ]
    for kind, title, body in history:
        add(kind, title, body, source="seed history")
