# Copyright (c) 2026, NDV and contributors
# For license information, please see license.txt

"""
Whitelisted endpoints for phone punching. ``allow_guest`` only where the passkey (or a single-use
link) is the authentication. Every failure shown to a phone is a ``MobilePunchError`` message.
"""

import frappe
from frappe import _
from frappe.rate_limiter import rate_limit

from biometric_integration.biometric_integration.mobile import config, door, enrol, punch, review


def _credential(value):
    credential = frappe.parse_json(value) if isinstance(value, str) else value
    if not isinstance(credential, dict):
        raise config.MobilePunchError(config.GENERIC_FAILURE)
    return credential


def _guarded(func, *args, **kwargs):
    """Run a flow, turning a refusal into a plain ``{"ok": False, "message"}`` reply."""
    if not config.is_enabled():
        return {"ok": False, "message": _("Phone punching is not switched on.")}
    try:
        return func(*args, **kwargs)
    except config.MobilePunchError as exc:
        return {"ok": False, "message": str(exc)}


@frappe.whitelist(allow_guest=True, methods=["GET", "POST"])
def status():
    """What the /punch page needs before it shows anything."""
    return {
        "enabled": config.is_enabled(),
        "doors": door.is_enabled(),
        "consent": {"version": config.CONSENT_VERSION, "text": config.CONSENT_TEXT},
    }


# ---- Enrolment by HR link -------------------------------------------------------------------


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(key="mobile_enrol", limit=30, seconds=600)
def enrol_start(token):
    def run():
        link = enrol.get_valid_link(token)
        return {"ok": True, **enrol.start(link.employee, enrol.PURPOSE_LINK, link.name)}

    return _guarded(run)


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(key="mobile_enrol", limit=30, seconds=600)
def enrol_finish(token, credential, device_label=None, consent=0):
    def run():
        link = enrol.get_valid_link(token)
        enrol.finish(
            _credential(credential),
            enrol.PURPOSE_LINK,
            employee=link.employee,
            link_name=link.name,
            device_label=device_label,
            consent=frappe.utils.cint(consent),
        )
        return {"ok": True, "message": _("This phone is ready. You can now punch.")}

    return _guarded(run)


# ---- Self-service for employees who have a User --------------------------------------------


def _session_employee():
    employee = enrol.employee_for_session_user()
    if not employee:
        raise config.MobilePunchError("Your login is not linked to an active employee.")
    return employee


@frappe.whitelist(methods=["POST"])
def add_my_phone_start():
    return _guarded(lambda: {"ok": True, **enrol.start(_session_employee(), enrol.PURPOSE_SELF)})


@frappe.whitelist(methods=["POST"])
def add_my_phone_finish(credential, device_label=None, consent=0):
    def run():
        enrol.finish(
            _credential(credential),
            enrol.PURPOSE_SELF,
            employee=_session_employee(),
            device_label=device_label,
            consent=frappe.utils.cint(consent),
        )
        return {"ok": True, "message": _("This phone is ready. You can now punch.")}

    return _guarded(run)


# ---- Punching ------------------------------------------------------------------------------


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(key="mobile_punch_options", limit=300, seconds=60)
def punch_options():
    return _guarded(lambda: {"ok": True, "options": punch.issue_options()})


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(key="mobile_punch_submit", limit=300, seconds=60)
def punch_submit(credential, latitude, longitude, accuracy, client_time=None):
    request = getattr(frappe.local, "request", None)
    return _guarded(
        lambda: punch.submit(
            _credential(credential),
            latitude,
            longitude,
            accuracy,
            client_time=client_time,
            ip=getattr(frappe.local, "request_ip", None),
            user_agent=request.headers.get("User-Agent") if request else None,
        )
    )


# ---- Phone door unlock ---------------------------------------------------------------------


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(key="mobile_door_options", limit=120, seconds=60)
def door_options():
    return _guarded(lambda: {"ok": True, "options": door.issue_options()})


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(key="mobile_door_unlock", limit=120, seconds=60)
def door_unlock(credential, latitude, longitude, accuracy, client_time=None):
    return _guarded(
        lambda: door.unlock(
            _credential(credential),
            latitude,
            longitude,
            accuracy,
            client_time=client_time,
            ip=getattr(frappe.local, "request_ip", None),
        )
    )


# ---- HR ------------------------------------------------------------------------------------


@frappe.whitelist(methods=["POST"])
def issue_enrolment_link(employee):
    frappe.only_for(review.REVIEW_ROLES)
    return enrol.issue_link(employee)


@frappe.whitelist(methods=["POST"])
def review_punches(names, action, note=None):
    return review.review(frappe.parse_json(names), action, note)


@frappe.whitelist()
def pending_review_count():
    review.only_reviewers()
    return review.pending_count()
