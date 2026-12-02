# Copyright (c) 2026, NDV and contributors
# For license information, please see license.txt

"""Passkey revocation when an employee leaves, and the GPS retention purge."""

import frappe
from biometric_integration.biometric_integration import activity
from frappe.utils import add_to_date, now_datetime

from biometric_integration.biometric_integration.mobile import config


def revoke_on_employee_update(doc, method=None):
    """Employee doc event: disable every passkey once the employee is no longer Active."""
    if doc.status != "Active":
        count = frappe.db.count("Employee Passkey", {"employee": doc.name, "enabled": 1})
        disable_passkeys(doc.name)
        if count:
            activity.security(
                "Phone Punching",
                f"{count} device(s) disabled because the employee is {doc.status}",
                severity="Info",
                employee=doc.name,
            )


def disable_passkeys(employee):
    frappe.db.sql(
        "UPDATE `tabEmployee Passkey` SET enabled = 0 WHERE employee = %s AND enabled = 1", employee
    )


def revoke_all(employee):
    """HR action for a lost or stolen phone: disable every passkey of the employee. Returns how many."""
    count = frappe.db.count("Employee Passkey", {"employee": employee, "enabled": 1})
    disable_passkeys(employee)
    if count:
        activity.security(
            "Phone Punching",
            f"All devices revoked ({count})",
            severity="Warning",
            employee=employee,
        )
    return count


def clear_flag(name):
    """HR has looked at a flagged passkey and is satisfied. Returns True if a flag was cleared."""
    row = frappe.db.get_value("Employee Passkey", name, ["employee", "device_label", "flagged"], as_dict=True)
    if not row or not row.flagged:
        return False
    frappe.db.set_value("Employee Passkey", name, "flagged", 0, update_modified=False)
    activity.admin(
        "Phone Punching",
        f"Flag cleared on device passkey: {row.device_label}",
        message="The counter regression was reviewed and accepted.",
        employee=row.employee,
        reference_doctype="Employee Passkey",
        reference_name=name,
    )
    return True


def revoke_inactive_passkeys():
    """Daily safety net for status changes that bypassed the doc event (imports, SQL)."""
    frappe.db.sql(
        """
        UPDATE `tabEmployee Passkey` p
        JOIN `tabEmployee` e ON e.name = p.employee
        SET p.enabled = 0
        WHERE p.enabled = 1 AND e.status != 'Active'
        """
    )
    disabled = frappe.db.sql("SELECT ROW_COUNT()")[0][0]
    if disabled:
        activity.security(
            "Phone Punching",
            f"Daily check disabled {disabled} device(s) of employees who are no longer Active",
            severity="Warning",
        )


def purge_old_coordinates():
    """Blank raw coordinates older than the retention period; keep site, distance and result."""
    days = int(config.get_setting("gps_retention_days", 90))
    if days <= 0:
        return 0
    cutoff = add_to_date(now_datetime(), days=-days)
    frappe.db.sql(
        """
        UPDATE `tabEmployee Checkin` c
        JOIN `tabMobile Punch` m ON m.name = c.custom_mobile_punch
        SET c.custom_latitude = 0, c.custom_longitude = 0
        WHERE m.server_time < %s AND m.coordinates_purged = 0
        """,
        cutoff,
    )
    frappe.db.sql(
        """
        UPDATE `tabMobile Punch`
        SET latitude = 0, longitude = 0, accuracy = 0, coordinates_purged = 1
        WHERE server_time < %s AND coordinates_purged = 0
        """,
        cutoff,
    )
    return frappe.db.sql("SELECT ROW_COUNT()")[0][0]
