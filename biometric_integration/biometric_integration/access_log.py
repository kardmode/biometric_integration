# Copyright (c) 2026, NDV and contributors
# For license information, please see license.txt

import frappe
from frappe.utils import now_datetime


# Door events worth a Security entry. A plain Denied counts when we know who it was (or it came from a phone):
# a terminal refusing an unknown face a hundred times a day would only bury the rest.
ALARM_STATUSES = {
    "Duress Alarm": "Error",
    "Tamper Alarm": "Error",
    "Door Forced Open": "Error",
    "Blacklist Attempt": "Error",
    "Door Held Open Alert": "Warning",
}


def _note_security(log, employee_name=None):
    try:
        severity = ALARM_STATUSES.get(log.status)
        if not severity and log.status == "Denied" and (log.employee or log.access_method == "Mobile Passkey"):
            severity = "Warning"
        if not severity:
            return
        from biometric_integration.biometric_integration import activity

        who = f" ({employee_name or log.employee_name})" if (employee_name or log.employee_name) else ""
        activity.security(
            "Doors",
            f"{log.status} at {log.device}{who}",
            message=log.details,
            severity=severity,
            employee=log.employee,
            device=log.device,
            reference_doctype="Door Access Log",
            reference_name=log.name,
        )
    except Exception:
        pass


def log_door_event(
    device,
    status,
    access_method=None,
    details=None,
    employee=None,
    employee_name=None,
    card_id=None,
    timestamp=None,
):
    """
    Insert a Door Access Log row. Returns its name, or None if it could not be written.
    A failure is reported to the Error Log instead of being swallowed, because this table
    is the audit trail for who opened which door.
    """
    try:
        if not frappe.db.table_exists("Door Access Log"):
            return None
        log = frappe.new_doc("Door Access Log")
        log.update({
            "device": device,
            "timestamp": timestamp or now_datetime(),
            "status": status,
            "access_method": access_method,
            "employee": employee,
            "employee_name": employee_name,
            "card_id": str(card_id) if card_id else None,
            "details": details,
        })
        log.insert(ignore_permissions=True)
        _note_security(log, employee_name)
        return log.name
    except Exception:
        from biometric_integration.biometric_integration import activity

        activity.problem(
            "Doors",
            "Door Access Log write failed",
            error=f"device={device} status={status} method={access_method}\n{frappe.get_traceback()}",
            device=device,
            employee=employee,
        )
        return None
