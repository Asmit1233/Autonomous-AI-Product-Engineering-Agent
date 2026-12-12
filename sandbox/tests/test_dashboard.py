from collections_app.dashboard import metric_definitions, queries
from tests.fixtures import make_db

ONLY_SUCCESS = [
    ("P-1", "ACC-1", "A-101", 100.0, "SUCCESS", "2026-12-02T05:00:00Z", "UPI"),
    ("P-2", "ACC-2", "A-102", 50.5, "SUCCESS", "2026-12-03T05:00:00Z", "UPI"),
    ("P-3", "ACC-2", "A-102", 999.0, "SUCCESS", "2026-11-03T05:00:00Z", "UPI"),
]


def test_total_collected_only_counts_requested_month():
    conn = make_db(payments=ONLY_SUCCESS)
    assert queries.total_collected(conn, "2026-12") == 150.5


def test_agent_wise_collected_counts_successful_payments():
    conn = make_db()
    assert queries.agent_wise_collected(conn, "2026-12") == {"A-101": 11500.0, "A-102": 4000.0}


def test_portfolio_summary_keeps_written_off_accounts():
    # Business rule: written-off accounts stay in the portfolio so recoveries can be tracked.
    summary = queries.portfolio_summary(make_db())
    assert summary["WRITTEN_OFF"] == 1
    assert summary["TOTAL"] == 5


def test_recovery_rate_is_a_ratio():
    rate = metric_definitions.recovery_rate(make_db(), "2026-12")
    assert 0 <= rate <= 1
