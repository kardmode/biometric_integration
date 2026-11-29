# Copyright (c) 2026, NDV and contributors
# For license information, please see license.txt

"""
Tell HR when a punch needs a decision, and tell the employee what was decided.

Alerts are in-app notifications (the bell); whether they also arrive by email follows each person's
own Notification Settings. A failure here is logged and never stops a punch or a review.
Messages carry the site and distance, never coordinates.
"""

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


def _log(for_user, subject, doc, from_user=None):
    frappe.get_doc(
        {
            "doctype": "Notification Log",
            "type": "Alert",
            "for_user": for_user,
            "from_user": from_user or "Administrator",
            "subject": subject,
            "document_type": "Mobile Punch",
            "document_name": doc.name,
        }
    ).insert(ignore_permissions=True)


def notify_pending(doc):
    """A punch just went to Pending Review: tell every HR Manager."""
    if not _setting("notify_hr_on_review"):
        return
    try:
        employee_name = frappe.db.get_value("Employee", doc.employee, "employee_name") or doc.employee
        where = f"{round(doc.distance_m or 0)} m from {doc.site}" if doc.site else "no matching site"
        subject = _("Phone punch needs review: {0}, {1}").format(employee_name, where)
        for user in hr_recipients():
            _log(user, subject, doc)
    except Exception:
        frappe.log_error(title="Mobile punch review alert failed", message=frappe.get_traceback())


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
