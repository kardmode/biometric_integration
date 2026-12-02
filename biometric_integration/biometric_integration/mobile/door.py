# Copyright (c) 2026, NDV and contributors
# For license information, please see license.txt

"""
Phone door unlock: a passkey proves which employee, a GPS fix proves they are at the door, and the
door's own access rules decide whether that employee may open it. Opens only the nearest door that
is ticked "Allow Unlock from Phone". Nothing is queued for review: it either opens or it does not.

GPS coordinates are never written to the Door Access Log (only the distance and accuracy), so the
purge job has nothing to blank there.
"""

import frappe
from biometric_integration.biometric_integration import activity
from frappe import _
from frappe.utils import now_datetime

from biometric_integration.biometric_integration.access_log import log_door_event
from biometric_integration.biometric_integration.mobile import config, geo, punch

ACCESS_METHOD = "Mobile Passkey"
# Why a phone unlock was refused at a door. The first two are technical and not suspicious on their own,
# so the daily note to HR leaves them out of its count of refused attempts.
REASON_IMPRECISE = "GPS too imprecise"
REASON_CLOCK = "phone clock is wrong"
REASON_COMPUTER = "computer browser"
REASON_COUNTER = "passkey counter went backwards"
REASON_NOT_ALLOWED = "phone access not allowed for this employee"
BENIGN_REASONS = (REASON_IMPRECISE, REASON_CLOCK)

DOOR_FIELDS = [
    "name",
    "phone_unlock_label",
    "phone_unlock_latitude",
    "phone_unlock_longitude",
    "phone_unlock_radius_m",
    "phone_unlock_max_accuracy_m",
]


def is_enabled():
    return config.is_enabled() and bool(config.get_setting("door_unlock_enabled", 0))


def issue_options():
    if not is_enabled():
        raise config.MobilePunchError(_("Opening doors from a phone is not switched on."))
    return punch.issue_options(purpose="door")


def phone_doors():
    """Doors that can be opened from a phone and have a position."""
    rows = frappe.get_all(
        "Biometric Device",
        filters={"enable_access_control": 1, "allow_phone_unlock": 1},
        fields=DOOR_FIELDS,
    )
    return [r for r in rows if r.phone_unlock_latitude or r.phone_unlock_longitude]


def nearest_door(lat, lng, doors):
    """(door, distance in metres) for the closest door, or (None, None)."""
    best, best_distance = None, None
    for door in doors:
        distance = geo.haversine_m(lat, lng, door.phone_unlock_latitude, door.phone_unlock_longitude)
        if best is None or distance < best_distance:
            best, best_distance = door, distance
    return best, best_distance


def label(door):
    return door.phone_unlock_label or door.name


def shift_allows(device, employee, when=None):
    """
    The door's Biometric Access Shift for this employee (their own row, else a matching role row)
    must be running now. No shift on the row, or an open-to-all door, means any time.
    Returns (ok, reason).
    """
    if device.get("allow_all_active_employees"):
        return True, None
    shifts = []
    for row in device.get("allowed_employees") or []:
        if row.get("employee") == employee.name:
            shifts.append(row.get("access_shift"))
    role_shift = {
        r.get("access_role"): r.get("access_shift") for r in device.get("allowed_access_roles") or [] if r.get("access_role")
    }
    for row in employee.get("custom_biometric_access_roles") or []:
        name = row.get("access_role")
        if name in role_shift:
            shifts.append(role_shift[name])
    if not shifts or any(not s for s in shifts):
        return True, None  # a row without a shift is open all day
    reason = None
    for shift in shifts:
        try:
            active, msg = frappe.get_cached_doc("Biometric Access Shift", shift).is_active_now(dt_obj=when)
        except Exception:
            return True, None
        if active:
            return True, None
        reason = msg
    return False, reason


def unlock(credential, latitude, longitude, accuracy, client_time=None, ip=None, user_agent=None, touch_points=None, ua_mobile=None):
    """Handle one phone unlock. Returns a dict for the phone; raises MobilePunchError for a refusal."""
    if not is_enabled():
        raise config.MobilePunchError(_("Opening doors from a phone is not switched on."))
    try:
        lat, lng, acc = geo.parse_coordinates(latitude, longitude, accuracy)
    except ValueError:
        raise config.MobilePunchError(_("We could not read your location. Allow location access and try again."))

    passkey, new_count, regressed = punch._verify_assertion(credential, purpose="door")
    now = now_datetime()
    updates = {"last_used": now, "sign_count": max(new_count, passkey.sign_count or 0)}
    if regressed:
        updates["flagged"] = 1
    frappe.db.set_value("Employee Passkey", passkey.name, updates, update_modified=False)

    # The passkey is verified, so we know who. Find the door: from here on, a refusal that happens
    # at a door (inside its radius) is written to the Door Access Log. Far-away attempts are not,
    # because there is no door to attach them to and anyone anywhere could produce them.
    door, distance = nearest_door(lat, lng, phone_doors())
    in_range = bool(door) and distance <= (door.phone_unlock_radius_m or 0)
    detail = (
        f"from phone, about {round(distance)} m from the door, GPS accuracy about {round(acc)} m" if door else ""
    )
    who = frappe.db.get_value("Employee", passkey.employee, "employee_name")

    def refuse(reason, message):
        if in_range:
            log_door_event(
                device=door.name,
                status="Denied",
                access_method=ACCESS_METHOD,
                details=f"Phone unlock refused ({reason}), {detail}",
                employee=passkey.employee,
                employee_name=who,
                timestamp=now,
            )
        raise config.MobilePunchError(message)

    if regressed:
        refuse(REASON_COUNTER, config.GENERIC_FAILURE)
    try:
        emp = punch._check_employee(passkey.employee)
    except config.MobilePunchError as exc:
        refuse(REASON_NOT_ALLOWED, str(exc))
    if geo.is_desktop_browser(user_agent, *geo.parse_device_hints(touch_points, ua_mobile)) and punch.desktop_action() != "Allow":
        refuse(REASON_COMPUTER, _("Please use your phone to open doors."))
    if abs(geo.clock_skew_seconds(punch._client_time(client_time), now) or 0) > geo.CLOCK_SKEW_SECONDS:
        refuse(REASON_CLOCK, _("Your phone's clock is wrong. Set it to automatic and try again."))

    if not in_range:
        raise config.MobilePunchError(_("You are not close enough to a door that opens from a phone."))
    if acc > (door.phone_unlock_max_accuracy_m or 0):
        refuse(
            REASON_IMPRECISE,
            _("Your location is too imprecise (about {0} m). Move closer to the door and try again.").format(round(acc)),
        )

    device = frappe.get_doc("Biometric Device", door.name)
    employee = frappe.get_doc("Employee", passkey.employee)
    name = label(door)

    allowed = device.is_employee_physically_authorized(employee_doc=employee)
    reason = None if allowed else "not on this door's access list"
    if allowed:
        allowed, reason = shift_allows(device, employee, when=now)
    if not allowed:
        log_door_event(
            device=device.name,
            status="Denied",
            access_method=ACCESS_METHOD,
            details=f"Phone unlock refused ({reason}), {detail}",
            employee=employee.name,
            employee_name=employee.employee_name,
            timestamp=now,
        )
        raise config.MobilePunchError(_("You are not allowed to open {0} right now. Ask HR.").format(name))

    try:
        device._pulse_relay()
    except Exception:
        activity.problem("Doors", "Phone door unlock failed", device=device.name, employee=employee.name)
        log_door_event(
            device=device.name,
            status="Denied",
            access_method=ACCESS_METHOD,
            details=f"Phone unlock authorised but the relay did not respond, {detail}",
            employee=employee.name,
            employee_name=employee.employee_name,
            timestamp=now,
        )
        raise config.MobilePunchError(_("{0} did not respond. Try again, or use the reader.").format(name))

    frappe.db.set_value(
        "Biometric Device",
        device.name,
        {"last_unlock_time": now, "last_unlock_user": employee.get("user_id") or None},
        update_modified=False,
    )
    log_door_event(
        device=device.name,
        status="Granted",
        access_method=ACCESS_METHOD,
        details=f"Unlocked {detail}",
        employee=employee.name,
        employee_name=employee.employee_name,
        timestamp=now,
    )
    return {"ok": True, "message": _("{0} unlocked.").format(name), "door": name, "employee_name": emp.employee_name}
