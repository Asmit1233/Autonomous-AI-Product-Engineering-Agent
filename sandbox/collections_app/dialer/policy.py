"""Decides whether an agent may place a call right now.

The calling window comes from config.json and implements the regulator's
rule on recovery-call hours (see docs/business_rules.md).
"""
import json
import os

from collections_app.db import APP_ROOT


def load_config():
    with open(os.path.join(APP_ROOT, "config.json")) as f:
        return json.load(f)


def can_call(local_time_hhmm, config=None):
    """Return (allowed, reason) for a call attempted at local time 'HH:MM'."""
    window = (config or load_config())["calling_window"]
    if window["start"] <= local_time_hhmm < window["end"]:
        return True, "OK"
    return False, "OUTSIDE_CALLING_WINDOW"
