# Copyright (c) 2026, NDV and contributors
# For license information, please see license.txt

import frappe
from frappe.utils import now_datetime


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
        return log.name
    except Exception:
        frappe.log_error(
            title="Door Access Log write failed",
            message=f"device={device} status={status} method={access_method}\n{frappe.get_traceback()}",
        )
        return None
