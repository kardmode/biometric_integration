# Copyright (c) 2026, NDV and contributors
# For license information, please see license.txt

"""
Nightly clean-up of the records this app keeps, driven by Biometric Log Settings. Every number is in days
and 0 keeps everything, so nothing is deleted until someone chooses to. (The Activity Log and the finished
terminal events are cleaned by their own jobs, with their own settings in the same place.)
"""

import frappe
from frappe.utils import add_days, now_datetime

from biometric_integration.biometric_integration import activity

BATCH = 5000


def _days(fieldname):
    """The setting in days, or 0 (keep everything) when empty or negative."""
    value = int(activity.get_setting(fieldname, 0))
    return value if value > 0 else 0


def purge_door_log():
    days = _days("door_log_days")
    if not days:
        return 0
    cutoff = add_days(now_datetime(), -days)
    names = frappe.get_all("Door Access Log", filters={"timestamp": ["<", cutoff]}, pluck="name", limit=BATCH)
    if names:
        frappe.db.delete("Door Access Log", {"name": ["in", names]})
    return len(names)


def purge_mobile_punches():
    """Old Accepted and Rejected punches. Pending Review is never touched; the checkin keeps existing."""
    days = _days("mobile_punch_days")
    if not days:
        return 0
    cutoff = add_days(now_datetime(), -days)
    names = frappe.get_all(
        "Mobile Punch",
        filters={"server_time": ["<", cutoff], "status": ["in", ["Accepted", "Rejected"]]},
        pluck="name",
        limit=BATCH,
    )
    if not names:
        return 0
    frappe.db.sql("UPDATE `tabEmployee Checkin` SET custom_mobile_punch = NULL WHERE custom_mobile_punch IN %s", (tuple(names),))
    frappe.db.delete("Mobile Punch", {"name": ["in", names]})
    return len(names)


def purge_disabled_passkeys():
    days = _days("disabled_passkey_days")
    if not days:
        return 0
    cutoff = add_days(now_datetime(), -days)
    names = frappe.get_all("Employee Passkey", filters={"enabled": 0, "modified": ["<", cutoff]}, pluck="name", limit=BATCH)
    if not names:
        return 0
    frappe.db.sql("UPDATE `tabMobile Punch` SET passkey = NULL WHERE passkey IN %s", (tuple(names),))
    frappe.db.delete("Employee Passkey", {"name": ["in", names]})
    return len(names)


def purge_enrolment_links():
    days = _days("enrolment_link_days")
    if not days:
        return 0
    cutoff = add_days(now_datetime(), -days)
    names = frappe.db.sql(
        """
        SELECT name FROM `tabPasskey Enrolment Link`
        WHERE creation < %s AND (used_on IS NOT NULL OR expires_on < %s)
        LIMIT %s
        """,
        (cutoff, now_datetime(), BATCH),
        pluck=True,
    )
    if names:
        frappe.db.delete("Passkey Enrolment Link", {"name": ["in", names]})
    return len(names)


def purge_all():
    """Daily: apply every retention setting, then leave one Info entry saying what was removed."""
    removed = {
        "door log entries": purge_door_log(),
        "mobile punches": purge_mobile_punches(),
        "disabled passkeys": purge_disabled_passkeys(),
        "enrolment links": purge_enrolment_links(),
    }
    summary = ", ".join(f"{count} {label}" for label, count in removed.items() if count)
    if summary:
        activity.record(
            "Settings",
            "Info",
            f"Retention clean-up removed {summary}",
            message="Set by Biometric Log Settings.",
        )
    return removed
