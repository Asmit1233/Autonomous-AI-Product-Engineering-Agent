from collections_app.dialer.policy import can_call

CONFIG = {"calling_window": {"start": "08:00", "end": "19:00"}}


def test_call_allowed_inside_window():
    assert can_call("10:30", CONFIG) == (True, "OK")


def test_call_blocked_at_and_after_7pm():
    assert can_call("19:00", CONFIG) == (False, "OUTSIDE_CALLING_WINDOW")
    assert can_call("20:15", CONFIG) == (False, "OUTSIDE_CALLING_WINDOW")


def test_call_blocked_before_8am():
    assert can_call("07:59", CONFIG)[0] is False
