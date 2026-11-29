# Copyright (c) 2026, NDV and contributors
# For license information, please see license.txt

"""
Tell HR when a punch needs a decision, and tell the employee what was decided.

Alerts are in-app notifications (the bell); whether they also arrive by email follows each person's
own Notification Settings. A failure here is logged and never stops a punch or a review.
Messages carry the site and distance, never coordinates.
"""

import datetime

import frappe
from frappe import _

from biometric_integration.biometric_integration.mobile import config

HR_ROLE = "HR Manager"


def _setting(fieldname, default=1):
    return bool(config.get_setting(fieldname, default))


def hr_recipients():
    """Enabled users with the HR Manager role."""
    users = frappe.get_all("Has Role", filters={"role": HR_ROLE, "parenttype": "User"}, pluck="parent")
    if not users:
        return []
    return frappe.get_all("User", filters={"name": ["in", users], "enabled": 1}, pluck="name")


def _log(for_user, subject, doc, from_user=None, document_type="Mobile Punch"):
    frappe.get_doc(
        {
            "doctype": "Notification Log",
            "type": "Alert",
            "for_user": for_user,
            "from_user": from_user or "Administrator",
            "subject": subject,
            "document_type": document_type,
            "document_name": doc.name,
        }
    ).insert(ignore_permissions=True)


def notify_pending(doc):
    """A punch just went to Pending Review: tell every HR Manager."""
    if not _setting("notify_hr_on_review"):
        return
    try:
        employee_name = frappe.db.get_value("Employee", doc.employee, "employee_name") or doc.employee
        flags = (doc.get("flags_text") or "") if hasattr(doc, "get") else ""
        if "no_gps" in flags:
            where = "GPS not working"
        elif "shared_phone" in flags:
            where = "same phone as another employee"
        elif "desktop_browser" in flags:
            where = "computer browser"
        else:
            where = f"{round(doc.distance_m or 0)} m from {doc.site}" if doc.site else "no matching site"
        subject = _("Phone punch needs review: {0}, {1}").format(employee_name, where)
        for user in hr_recipients():
            _log(user, subject, doc)
    except Exception:
        frappe.log_error(title="Mobile punch review alert failed", message=frappe.get_traceback())


def notify_enrolled(passkey, via):
    """A phone was just enrolled: tell every HR Manager who and which phone, so a surprise is noticed."""
    if not _setting("notify_hr_on_enrolment"):
        return
    try:
        employee_name = frappe.db.get_value("Employee", passkey.employee, "employee_name") or passkey.employee
        subject = _("Device enrolled: {0} added '{1}' using {2}").format(employee_name, passkey.device_label, _(via))
        for user in hr_recipients():
            _log(user, subject, passkey, document_type="Employee Passkey")
    except Exception:
        frappe.log_error(title="Mobile punch enrolment alert failed", message=frappe.get_traceback())


def notify_decision(doc, status, reviewer, note=None):
    """HR decided: tell the employee, in-app if they have a login, by email if that is switched on."""
    try:
        verdict = _("approved") if status == "Accepted" else _("rejected")
        subject = _("Your phone punch of {0} was {1}.").format(frappe.utils.format_datetime(doc.server_time), verdict)
        if note:
            subject += " " + note[:200]
        employee = frappe.db.get_value("Employee", doc.employee, ["user_id", "company_email", "personal_email", "prefered_email"], as_dict=True)
        if not employee:
            return
        if _setting("notify_employee_on_decision") and employee.user_id and employee.user_id != reviewer:
            _log(employee.user_id, subject, doc, from_user=reviewer)
        address = employee.prefered_email or employee.company_email or employee.personal_email
        if _setting("email_employee_on_decision", default=0) and address:
            frappe.sendmail(recipients=[address], subject=_("Phone punch {0}").format(verdict), message=subject, delayed=True)
    except Exception:
        frappe.log_error(title="Mobile punch decision alert failed", message=frappe.get_traceback())


def _in_quiet_hours(moment, start, end):
    """True when a datetime falls between two times of day; the window may wrap past midnight."""
    t = moment.time()
    return (start <= t < end) if start <= end else (t >= start or t < end)


def quiet_window():
    """
    (start, end) times of day for the door digest. A site that had settings before these fields existed
    reads 0 and 0 until HR sets them, which would be an empty window, so equal hours mean the default
    22:00 to 05:00.
    """
    start = int(config.get_setting("door_quiet_from_hour", 22)) % 24
    end = int(config.get_setting("door_quiet_to_hour", 5)) % 24
    if start == end:
        start, end = 22, 5
    return datetime.time(start, 0), datetime.time(end, 0)


def door_digest():
    """
    Daily: tell HR about phone door unlocks that happened in the quiet hours, or several refused tries.
    Sent once per run and only when there is something to report.
    """
    if not config.is_enabled() or not config.get_setting("door_digest_enabled", 1):
        return None
    try:
        start, end = quiet_window()
        since = frappe.utils.add_to_date(frappe.utils.now_datetime(), hours=-24)
        rows = frappe.get_all(
            "Door Access Log",
            filters={"access_method": "Mobile Passkey", "timestamp": [">=", since]},
            fields=["name", "status", "timestamp", "employee_name", "device", "details"],
            order_by="timestamp asc",
        )
        odd = [r for r in rows if r.status == "Granted" and _in_quiet_hours(frappe.utils.get_datetime(r.timestamp), start, end)]
        from biometric_integration.biometric_integration.mobile.door import BENIGN_REASONS

        denied = [
            r for r in rows if r.status == "Denied" and not any(reason in (r.details or "") for reason in BENIGN_REASONS)
        ]
        if not odd and len(denied) < 3:
            return None
        parts = []
        if odd:
            who = ", ".join(sorted({r.employee_name or "unknown" for r in odd}))
            parts.append(_("{0} phone door unlock(s) between {1} and {2} ({3})").format(len(odd), start, end, who))
        if len(denied) >= 3:
            parts.append(_("{0} phone door unlock(s) refused").format(len(denied)))
        subject = "; ".join(parts)
        anchor = frappe._dict(name=(odd or denied)[0].name)
        for user in hr_recipients():
            _log(user, subject, anchor, document_type="Door Access Log")
        return subject
    except Exception:
        frappe.log_error(title="Phone door digest failed", message=frappe.get_traceback())
        return None
