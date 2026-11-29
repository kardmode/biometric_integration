# Copyright (c) 2026, NDV and contributors
# For license information, please see license.txt

"""Punching from a phone: verify the passkey, check the fence, record the attempt, create the checkin."""

import frappe
from frappe.utils import add_to_date, get_datetime, now_datetime

from biometric_integration.biometric_integration.checkin_utils import record_checkin
from biometric_integration.biometric_integration.mobile import alerts, config, geo

SITE_FIELDS = ["name", "latitude", "longitude", "radius_m", "max_accuracy_m", "out_of_fence_action"]


def issue_options(purpose="punch"):
    """Request options for a punch (or a door unlock); the challenge is stored single-use for 120 seconds."""
    from biometric_integration.biometric_integration.mobile import engine

    options, challenge = engine.authentication_options(config.get_rp_id())
    config.store_challenge(challenge, {"purpose": purpose})
    return options


def allowed_sites(employee):
    """Enabled sites this employee may punch at (all, or only where they are listed)."""
    sites = frappe.get_all(
        "Attendance Site", filters={"enabled": 1}, fields=SITE_FIELDS + ["restrict_employees"]
    )
    restricted = [s.name for s in sites if s.restrict_employees]
    listed = set()
    if restricted:
        listed = set(
            frappe.get_all(
                "Attendance Site Employee",
                filters={"parenttype": "Attendance Site", "parent": ["in", restricted], "employee": employee},
                pluck="parent",
            )
        )
    return [s for s in sites if not s.restrict_employees or s.name in listed]


def _last_fix(employee, within_hours=24):
    """The employee's previous punch that still has coordinates: (lat, lng, time) or None."""
    since = add_to_date(now_datetime(), hours=-within_hours)
    rows = frappe.get_all(
        "Mobile Punch",
        filters={
            "employee": employee,
            "status": ["!=", "Rejected"],
            "coordinates_purged": 0,
            "latitude": ["is", "set"],
            "server_time": [">=", since],
        },
        fields=["latitude", "longitude", "server_time"],
        order_by="server_time desc",
        limit=1,
    )
    if not rows:
        return None
    return rows[0].latitude, rows[0].longitude, get_datetime(rows[0].server_time)


MAX_ATTEMPTS_PER_MINUTE = 20


def _throttle(passkey_name):
    """Stop one passkey from being hammered (a stolen phone, a stuck script): 20 attempts a minute."""
    cache = frappe.cache()
    key = cache.make_key(f"bio_mobile_attempts:{passkey_name}")
    count = cache.incrby(key, 1)
    if count == 1:
        cache.expire(key, 60)
    if count > MAX_ATTEMPTS_PER_MINUTE:
        raise config.MobilePunchError("Too many attempts. Wait a minute and try again.")


def _verify_assertion(credential, purpose="punch"):
    """Resolve and verify the passkey. Returns (passkey row, new sign count, regressed)."""
    from biometric_integration.biometric_integration.mobile import engine

    try:
        challenge = engine.challenge_from_client_data(credential)
    except engine.EngineError:
        raise config.MobilePunchError(config.GENERIC_FAILURE)
    payload = config.consume_challenge(challenge)
    if not payload or payload.get("purpose") != purpose:
        raise config.MobilePunchError(config.GENERIC_FAILURE)

    credential_id = credential.get("rawId") or credential.get("id")
    passkey = frappe.db.get_value(
        "Employee Passkey",
        {"credential_id": credential_id, "enabled": 1},
        ["name", "employee", "public_key", "sign_count", "last_used", "user_handle"],
        as_dict=True,
    )
    if not passkey:
        raise config.MobilePunchError(config.GENERIC_FAILURE)
    _throttle(passkey.name)
    handle = (credential.get("response") or {}).get("userHandle")
    if handle and passkey.user_handle and handle != passkey.user_handle:
        raise config.MobilePunchError(config.GENERIC_FAILURE)

    try:
        new_count = engine.verify_authentication(
            credential, challenge, config.get_rp_id(), config.get_origin(), passkey.public_key
        )
    except engine.EngineError:
        raise config.MobilePunchError(config.GENERIC_FAILURE)
    return passkey, new_count, engine.sign_count_regressed(passkey.sign_count or 0, new_count)


def _check_employee(employee):
    row = frappe.db.get_value("Employee", employee, ["status", "employee_name", "custom_mobile_punch_allowed"], as_dict=True)
    if not row or row.status != "Active" or not row.custom_mobile_punch_allowed:
        raise config.MobilePunchError("Phone punching is not available for you. Ask HR.")
    return row


def submit(credential, latitude, longitude, accuracy, client_time=None, ip=None, user_agent=None):
    """
    Handle one punch attempt. Returns a dict for the phone, or raises MobilePunchError for a
    refusal that is not worth a record (could not verify the passkey).
    """
    if not config.is_enabled():
        raise config.MobilePunchError("Phone punching is not switched on.")
    try:
        lat, lng, acc = geo.parse_coordinates(latitude, longitude, accuracy)
    except ValueError:
        raise config.MobilePunchError("We could not read your location. Allow location access and try again.")

    passkey, new_count, regressed = _verify_assertion(credential)
    employee = passkey.employee
    emp = _check_employee(employee)

    now = now_datetime()
    sites = allowed_sites(employee)
    site, distance = geo.nearest_site(lat, lng, sites)

    prev = _last_fix(employee)
    flags = geo.collect_flags(
        first_use=not passkey.last_used,
        skew_seconds=geo.clock_skew_seconds(client_time, now),
        same_spot_as_last=geo.same_spot(prev and prev[:2], (lat, lng)),
        travel_speed_kmh=geo.speed_kmh(prev, (lat, lng, now)),
        max_speed_kmh=int(config.get_setting("max_speed_kmh", 150)) or 150,
        sign_count_regressed=regressed,
    )

    record = {
        "doctype": "Mobile Punch",
        "employee": employee,
        "server_time": now,
        "client_time": _client_time(client_time),
        "latitude": lat,
        "longitude": lng,
        "accuracy": acc,
        "passkey": passkey.name,
        "ip_address": (ip or "")[:140],
        "user_agent": (user_agent or "")[:500],
    }

    # advance the counter and last-used even for a refused punch: the phone did authenticate
    updates = {"last_used": now, "sign_count": max(new_count, passkey.sign_count or 0)}
    if regressed:
        updates["flagged"] = 1
    frappe.db.set_value("Employee Passkey", passkey.name, updates, update_modified=False)

    if not site:
        return _save(record, "Rejected", flags + ["no_site"], "You are not set up to punch at any site. Ask HR.")
    record.update(site=site.name, distance_m=round(distance, 1), within_fence=1 if distance <= site.radius_m else 0)

    if acc > site.max_accuracy_m:
        return _save(
            record,
            "Rejected",
            flags + ["low_accuracy"],
            f"Your location is too imprecise (about {round(acc)} m). Move to an open area and try again.",
        )

    status = geo.decide_status(bool(record["within_fence"]), site.out_of_fence_action, flags)
    if status == "Rejected":
        return _save(
            record, status, flags, f"You are about {round(distance)} m from {site.name}, outside the allowed area."
        )
    if status == "Pending Review":
        reason = (
            f"You are about {round(distance)} m from {site.name}, outside the allowed area."
            if not record["within_fence"]
            else "This punch needs a quick check."
        )
        return _save(record, status, flags, f"Sent to HR for review. {reason}")

    return _save(record, status, flags, None, emp=emp)


def _client_time(value):
    if not value:
        return None
    try:
        dt = get_datetime(value)
        return dt.astimezone().replace(tzinfo=None) if dt.tzinfo else dt
    except Exception:
        return None


def _save(record, status, flags, message, emp=None):
    """Insert the Mobile Punch; for Accepted also create the Employee Checkin."""
    doc = frappe.get_doc({**record, "status": status, "flags_text": ", ".join(flags)})
    doc.insert(ignore_permissions=True)
    if status == "Pending Review":
        alerts.notify_pending(doc)
    result = {
        "ok": status == "Accepted",
        "status": status,
        "message": message,
        "punch": doc.name,
        "site": record.get("site"),
        "distance_m": record.get("distance_m"),
        "time": str(record["server_time"]),
    }
    if status == "Accepted":
        checkin = create_checkin(doc)
        result["message"] = checkin["message"]
        result["duplicate"] = checkin["duplicate"]
        result["employee_name"] = emp.employee_name if emp else None
    return result


def create_checkin(doc):
    """
    Create the Employee Checkin for an accepted Mobile Punch (also used by review approval).
    Direction is left empty: HRMS pairs IN/OUT from the shift's alternating-entries setting.
    """
    window = int(config.get_setting("cooldown_minutes", 5))
    result = record_checkin(
        None,
        doc.server_time,
        device_id=f"Mobile: {doc.site}" if doc.site else "Mobile",
        cooldown_minutes=window,
        employee={"name": doc.employee},
    )
    if result["status"] == "created":
        frappe.db.set_value(
            "Employee Checkin",
            result["name"],
            {"custom_mobile_punch": doc.name, "custom_latitude": doc.latitude, "custom_longitude": doc.longitude},
            update_modified=False,
        )
    if result["status"] in ("created", "duplicate"):
        frappe.db.set_value("Mobile Punch", doc.name, "employee_checkin", result["name"], update_modified=False)
    duplicate = result["status"] == "duplicate"
    if result["status"] not in ("created", "duplicate"):
        message = "Your punch was saved but the attendance entry could not be created. HR has been told."
        frappe.log_error(title="Mobile punch checkin failed", message=f"{doc.name}: {result}")
    elif duplicate:
        message = "You already punched a moment ago, so this one was not counted again."
    else:
        message = "Punch recorded."
    return {"message": message, "duplicate": duplicate, "result": result}

