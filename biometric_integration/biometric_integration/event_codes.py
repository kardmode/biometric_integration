# Copyright (c) 2026, NDV and contributors
# For license information, please see license.txt

"""
Hikvision event code tables and payload helpers.

Every hard-coded ``subEventType`` (minor code) the app reacts to lives in the tables
below so a firmware difference is a one-line change here, not a hunt through the webhook.

Codes marked "carried over" were in the original webhook code and have not been
re-verified against terminal firmware; 75 and 76 come from the Hikvision ACS event list
and docs/ACCESS_CONTROL_GUIDE.md (Major 5 / Minor 75 = Face Authentication Succeeded).
"""

from datetime import datetime

EMPLOYEE_KEYS = ("employeeNoString", "employeeNo", "cardNo", "employee_no")
TIME_KEYS = ("time", "dateTime", "eventTime", "recvTime")
SUB_TYPE_KEYS = ("subEventType", "subType", "minor")

# (minor codes, description keywords, (Door Access Log status, access method, details))
# Order matters: the first match wins.
ALARM_RULES = (
    ((67,), ("duress",), ("Duress Alarm", "Duress PIN", "Duress alarm triggered at terminal")),
    ((68,), ("blacklist", "black list"), ("Blacklist Attempt", "Blacklist Scan", "Blacklisted individual scan attempt detected")),
    ((72,), ("tamper",), ("Tamper Alarm", "Tamper Sensor", "Physical tamper sensor triggered on device casing")),
    ((39,), ("forced", "force"), ("Door Forced Open", "Door Position Sensor", "Door forced open without authorized unlock")),
    ((73,), ("held open", "timeout", "timed out"), ("Door Held Open Alert", "Door Position Sensor", "Door held open beyond permitted time limit")),
)

# Minor codes that mean "authentication failed". 75 (face verified) was wrongly in this
# set before, which turned every successful face scan into a "Denied" event.
DENIED_SUBTYPES = frozenset({2, 5, 76})  # 2 and 5 carried over, 76 = face verify failed
DENIED_KEYWORDS = ("fail", "denied")

CARD_SUBTYPES = frozenset({4, 5, 38})  # carried over
PIN_SUBTYPES = frozenset({15})  # carried over


def find_val(obj, keys):
    """Recursively search a nested dict/list for the first non-empty value of any key."""
    if not obj:
        return None
    if isinstance(obj, dict):
        for k in keys:
            if k in obj and obj[k] is not None and str(obj[k]).strip() != "":
                return obj[k]
        for v in obj.values():
            val = find_val(v, keys)
            if val:
                return val
    elif isinstance(obj, list):
        for item in obj:
            val = find_val(item, keys)
            if val:
                return val
    return None


def _inner(ev):
    sub_ev = ev.get("AccessControllerEvent") or ev.get("AcsEvent") or ev
    return sub_ev if isinstance(sub_ev, dict) else ev


def get_sub_type(ev):
    """Return the integer minor event code of an event payload, or None."""
    if not isinstance(ev, dict):
        return None
    sub_ev = _inner(ev)
    for k in SUB_TYPE_KEYS:
        val = sub_ev.get(k)
        if val is None:
            val = ev.get(k)
        if val is not None:
            try:
                return int(val)
            except (TypeError, ValueError):
                continue
    return None


def _description(ev):
    sub_ev = _inner(ev)
    return str(
        sub_ev.get("eventDescription")
        or sub_ev.get("eventType")
        or ev.get("eventDescription")
        or ev.get("eventType")
        or ""
    ).lower()


def classify_alarm_event(ev):
    """
    Return ``(status, method, details)`` if the event is a security alarm
    (duress, blacklist, tamper, door forced, door held open), else None.
    """
    if not isinstance(ev, dict):
        return None
    sub_type = get_sub_type(ev)
    desc = _description(ev)
    for codes, keywords, result in ALARM_RULES:
        if (sub_type is not None and sub_type in codes) or any(k in desc for k in keywords):
            return result
    return None


def classify_access_event(ev):
    """
    Classify a normal (non-alarm) access event.
    Returns a dict: ``is_denied``, ``status`` ("Granted"/"Denied"), ``method``.
    """
    sub_type = get_sub_type(ev)
    desc = str(ev.get("eventDescription") or _description(ev) or "").lower()
    is_denied = (sub_type in DENIED_SUBTYPES) or any(k in desc for k in DENIED_KEYWORDS)

    method = "Face Recognition"
    if sub_type in CARD_SUBTYPES or ev.get("cardNo"):
        method = "Keyfob / Card"
    elif sub_type in PIN_SUBTYPES:
        method = "Keypad PIN"

    return {
        "is_denied": is_denied,
        "status": "Denied" if is_denied else "Granted",
        "method": method,
        "sub_type": sub_type,
    }


def parse_event_time(value):
    """Parse a Hikvision timestamp (device local time, timezone suffix ignored) or return None."""
    if not value:
        return None
    for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(str(value)[:19], fmt)
        except ValueError:
            continue
    return None
