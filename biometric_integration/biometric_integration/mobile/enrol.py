# Copyright (c) 2026, NDV and contributors
# For license information, please see license.txt

"""Passkey enrolment: HR-issued single-use links, and self-service for employees with a User."""

import base64
import hashlib
import secrets

import frappe
from biometric_integration.biometric_integration import activity
from frappe import _
from frappe.utils import add_to_date, get_datetime, now_datetime

from biometric_integration.biometric_integration.mobile import config

DEFAULT_MAX_DEVICES = 3
MAX_DEVICES_CAP = 10
DEFAULT_LINK_HOURS = 4
MAX_LINK_HOURS = 72
PURPOSE_LINK = "enrol_link"
PURPOSE_SELF = "enrol_self"


def hash_token(token):
    return hashlib.sha256((token or "").encode()).hexdigest()


def max_devices():
    """The most enabled passkeys one employee may have: the setting, 1 to 10; 0 or empty means 3."""
    limit = int(config.get_setting("max_devices_per_employee", DEFAULT_MAX_DEVICES))
    if limit <= 0:
        return DEFAULT_MAX_DEVICES
    return min(limit, MAX_DEVICES_CAP)


def device_count(employee):
    return frappe.db.count("Employee Passkey", {"employee": employee, "enabled": 1})


def _check_room(employee):
    if device_count(employee) >= max_devices():
        raise config.MobilePunchError(_("You already have the most devices set up. Ask HR."))


def link_valid_hours():
    """How long a new enrolment link lives: the setting, 1 to 72 hours; 0 or empty means the default."""
    hours = int(config.get_setting("enrol_link_hours", DEFAULT_LINK_HOURS))
    if hours <= 0:
        return DEFAULT_LINK_HOURS
    return min(hours, MAX_LINK_HOURS)


def issue_link(employee, issued_by=None):
    """Create a single-use link for an Active employee. Returns the one-time URL and expiry."""
    status = frappe.db.get_value("Employee", employee, "status")
    if status != "Active":
        frappe.throw(frappe._("Only an Active employee can be enrolled."))
    if device_count(employee) >= max_devices():
        frappe.throw(
            frappe._("{0} already has {1} devices set up, the most allowed. Revoke one first.").format(
                employee, device_count(employee)
            )
        )
    token = secrets.token_urlsafe(32)
    doc = frappe.get_doc(
        {
            "doctype": "Passkey Enrolment Link",
            "employee": employee,
            "token_hash": hash_token(token),
            "expires_on": add_to_date(now_datetime(), hours=link_valid_hours()),
            "issued_by": issued_by or frappe.session.user,
        }
    )
    doc.insert(ignore_permissions=True)
    activity.security(
        "Phone Punching",
        f"Enrolment link issued for {employee}",
        message=f"Valid until {doc.expires_on}",
        severity="Info",
        employee=employee,
        user=issued_by or frappe.session.user,
        reference_doctype="Passkey Enrolment Link",
        reference_name=doc.name,
    )
    return {"url": f"{config.get_origin()}/punch?enrol={token}", "expires_on": doc.expires_on}


def get_valid_link(token):
    """The link row for a token, or MobilePunchError for unknown, used or expired."""
    row = frappe.db.get_value(
        "Passkey Enrolment Link",
        {"token_hash": hash_token(token)},
        ["name", "employee", "expires_on", "used_on"],
        as_dict=True,
    )
    if not row or row.used_on or get_datetime(row.expires_on) < now_datetime():
        raise config.MobilePunchError(_("This link is not valid or has expired. Ask HR for a new one."))
    return row


def _active_employee(employee):
    row = frappe.db.get_value("Employee", employee, ["name", "employee_name", "status"], as_dict=True)
    if not row or row.status != "Active":
        raise config.MobilePunchError(_("This employee is not active."))
    return row


def _user_handle_for(employee):
    """One random handle per employee, reused for every phone they enrol (not their Employee ID)."""
    existing = frappe.db.get_value(
        "Employee Passkey", {"employee": employee, "user_handle": ["is", "set"]}, "user_handle"
    )
    return existing or base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode()


def start(employee, purpose, link_name=None):
    """Return creation options for the employee's device, plus the consent notice to show first."""
    from biometric_integration.biometric_integration.mobile import engine

    emp = _active_employee(employee)
    _check_room(employee)
    handle = _user_handle_for(employee)
    existing = frappe.get_all(
        "Employee Passkey", filters={"employee": employee, "enabled": 1}, pluck="credential_id"
    )
    options, challenge = engine.registration_options(
        rp_id=config.get_rp_id(),
        rp_name=frappe.db.get_single_value("System Settings", "app_name") or "Attendance",
        employee=emp.name,
        employee_name=emp.employee_name,
        user_handle=base64.urlsafe_b64decode(handle + "=" * (-len(handle) % 4)),
        existing_credential_ids=existing,
    )
    config.store_challenge(
        challenge,
        {"purpose": purpose, "employee": employee, "link": link_name, "user_handle": handle},
    )
    return {
        "options": options,
        "employee_name": emp.employee_name,
        "consent": {"version": config.consent_version(), "text": config.consent_text()},
    }


def finish(credential, purpose, employee=None, link_name=None, device_label=None, consent=False):
    """Verify the creation response and store the passkey. Returns the Employee Passkey name."""
    from biometric_integration.biometric_integration.mobile import engine

    if not consent:
        raise config.MobilePunchError(_("Please read and accept the notice first."))
    try:
        challenge = engine.challenge_from_client_data(credential)
    except engine.EngineError:
        raise config.MobilePunchError(config.GENERIC_FAILURE)
    payload = config.consume_challenge(challenge)
    if (
        not payload
        or payload.get("purpose") != purpose
        or payload.get("employee") != employee
        or payload.get("link") != link_name
    ):
        raise config.MobilePunchError(config.GENERIC_FAILURE)
    _active_employee(employee)

    try:
        stored = engine.verify_registration(credential, challenge, config.get_rp_id(), config.get_origin())
    except engine.EngineError:
        activity.problem("Phone Punching", "Mobile punch enrolment failed", employee=employee)
        raise config.MobilePunchError(config.GENERIC_FAILURE)

    if frappe.db.exists("Employee Passkey", {"credential_id": stored["credential_id"]}):
        raise config.MobilePunchError(_("This phone is already enrolled."))
    _check_room(employee)  # again here: two links used at the same moment must not both fit

    if link_name:
        # Single use, even if two requests race: only the request whose UPDATE actually changed the row
        # (used_on was still empty) may go on. A second one finds it already used and changes nothing.
        frappe.db.sql(
            "UPDATE `tabPasskey Enrolment Link` SET used_on = %s WHERE name = %s AND used_on IS NULL",
            (now_datetime(), link_name),
        )
        if frappe.db.sql("SELECT ROW_COUNT()")[0][0] != 1:
            raise config.MobilePunchError(config.GENERIC_FAILURE)

    passkey = frappe.get_doc(
        {
            "doctype": "Employee Passkey",
            "employee": employee,
            "device_label": (device_label or "Phone")[:60],
            "enabled": 1,
            "user_handle": payload["user_handle"],
            "consent_version": config.consent_version(),
            "consent_acknowledged_on": now_datetime(),
            **stored,
        }
    )
    passkey.insert(ignore_permissions=True)
    from biometric_integration.biometric_integration.mobile import alerts

    via = "a link from HR" if link_name else "their own login"
    alerts.notify_enrolled(passkey, via=via)
    activity.security(
        "Phone Punching",
        f"Device enrolled: {passkey.device_label}",
        message=f"Enrolled using {via}.",
        severity="Info",
        employee=employee,
        reference_doctype="Employee Passkey",
        reference_name=passkey.name,
    )
    return passkey.name


def employee_for_session_user(user=None):
    """The Employee linked to the signed-in User, or None."""
    user = user or frappe.session.user
    if user == "Guest":
        return None
    return frappe.db.get_value("Employee", {"user_id": user, "status": "Active"}, "name")
