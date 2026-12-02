# Copyright (c) 2026, NDV and contributors
# For license information, please see license.txt

"""HR review of punches that were sent to the queue."""

import frappe
from biometric_integration.biometric_integration import activity
from frappe import _
from frappe.utils import now_datetime

from biometric_integration.biometric_integration.mobile import alerts, punch

REVIEW_ROLES = ("HR Manager", "System Manager")


def only_reviewers():
    frappe.only_for(REVIEW_ROLES)


def review(names, action, note=None):
    """
    Approve or reject Pending Review punches. Approval creates the Employee Checkin at the
    original punch time. Returns ``{"approved": n, "rejected": n, "skipped": n}``.
    """
    only_reviewers()
    if action not in ("approve", "reject"):
        frappe.throw(_("Action must be approve or reject."))
    counts = {"approved": 0, "rejected": 0, "skipped": 0}
    for name in names:
        row = frappe.db.get_value("Mobile Punch", name, "status", for_update=True)
        if row != "Pending Review":
            counts["skipped"] += 1
            continue
        doc = frappe.get_doc("Mobile Punch", name)
        new_status = "Accepted" if action == "approve" else "Rejected"
        frappe.db.set_value(
            "Mobile Punch",
            name,
            {
                "status": new_status,
                "reviewed_by": frappe.session.user,
                "reviewed_on": now_datetime(),
                "review_note": (note or "")[:500],
            },
            update_modified=False,
        )
        alerts.notify_decision(doc, new_status, frappe.session.user, note)
        activity.admin(
            "Phone Punching",
            f"Punch {'approved' if action == 'approve' else 'rejected'}: {doc.employee_name or doc.employee}",
            message=note or None,
            employee=doc.employee,
            reference_doctype="Mobile Punch",
            reference_name=name,
        )
        if action == "approve":
            punch.create_checkin(doc)
            counts["approved"] += 1
        else:
            counts["rejected"] += 1
    return counts


def pending_count():
    return frappe.db.count("Mobile Punch", {"status": "Pending Review"})
