# Copyright (c) 2026, NDV and contributors
# For license information, please see license.txt

"""Punching from a phone: verify the passkey, check the fence, record the attempt, create the checkin."""

import frappe
from biometric_integration.biometric_integration import activity
from frappe import _
from frappe.utils import add_to_date, get_datetime, now_datetime

from biometric_integration.biometric_integration.checkin_utils import record_checkin
from biometric_integration.biometric_integration.mobile import alerts, config, geo

# Flags that suggest something other than a person standing a little too far away.
SUSPICIOUS_FLAGS = ("impossible_travel", "shared_phone", "sign_count_regression", "desktop_browser")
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
            "accuracy": [">", 0],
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
        raise config.MobilePunchError(_("Too many attempts. Wait a minute and try again."))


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
    regressed = engine.sign_count_regressed(passkey.sign_count or 0, new_count)
    if regressed:
        activity.security(
            "Phone Punching",
            "Passkey counter went backwards (possible cloned passkey)",
            message=f"Stored {passkey.sign_count}, received {new_count}.",
            severity="Error",
            employee=passkey.employee,
            reference_doctype="Employee Passkey",
            reference_name=passkey.name,
        )
    return passkey, new_count, regressed


def _check_employee(employee):
    row = frappe.db.get_value("Employee", employee, ["status", "employee_name", "custom_mobile_punch_allowed"], as_dict=True)
    if not row or row.status != "Active" or not row.custom_mobile_punch_allowed:
        raise config.MobilePunchError(_("Phone punching is not available for you. Ask HR."))
    return row


def desktop_action():
    """What to do with a punch from a computer's browser: Send to review, Allow or Refuse."""
    return config.get_setting("desktop_browser_action", "Send to review")


def submit(credential, latitude, longitude, accuracy, client_time=None, ip=None, user_agent=None, touch_points=None, ua_mobile=None):
    """
    Handle one punch attempt. Returns a dict for the phone, or raises MobilePunchError for a
    refusal that is not worth a record (could not verify the passkey).
    """
    if not config.is_enabled():
        raise config.MobilePunchError(_("Phone punching is not switched on."))
    try:
        lat, lng, acc = geo.parse_coordinates(latitude, longitude, accuracy)
    except ValueError:
        raise config.MobilePunchError(_("We could not read your location. Allow location access and try again."))

    passkey, new_count, regressed = _verify_assertion(credential)
    employee = passkey.employee
    emp = _check_employee(employee)

    now = now_datetime()
    sites = allowed_sites(employee)
    site, distance = geo.nearest_site(lat, lng, sites)

    desktop = geo.is_desktop_browser(user_agent, *geo.parse_device_hints(touch_points, ua_mobile))
    action = desktop_action()
    prev = _last_fix(employee)
    flags = geo.collect_flags(
        first_use=not passkey.last_used,
        skew_seconds=geo.clock_skew_seconds(_client_time(client_time), now),
        same_spot_as_last=geo.same_spot(prev and prev[:2], (lat, lng)),
        travel_speed_kmh=geo.speed_kmh(prev, (lat, lng, now)),
        max_speed_kmh=int(config.get_setting("max_speed_kmh", 150)) or 150,
        sign_count_regressed=regressed,
        shared_phone=_same_phone_as_another_employee(employee, lat, lng, ip, user_agent),
        desktop_browser=desktop,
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

    if desktop and action == "Refuse":
        return _save(record, "Rejected", flags, _("Please use your phone to punch."))
    if not site:
        return _save(record, "Rejected", flags + ["no_site"], _("You are not set up to punch at any site. Ask HR."))
    record.update(site=site.name, distance_m=round(distance, 1), within_fence=1 if distance <= site.radius_m else 0)

    if acc > site.max_accuracy_m:
        return _save(
            record,
            "Rejected",
            flags + ["low_accuracy"],
            _("Your location is too imprecise (about {0} m). Move to an open area and try again.").format(round(acc)),
        )

    status = geo.decide_status(
        bool(record["within_fence"]),
        site.out_of_fence_action,
        flags,
        extra_blocking=("desktop_browser",) if action == "Send to review" else (),
    )
    if status == "Rejected":
        return _save(
            record,
            status,
            flags,
            _("You are about {0} m from {1}, outside the allowed area.").format(round(distance), site.name),
        )
    if status == "Pending Review":
        reason = (
            _("You are about {0} m from {1}, outside the allowed area.").format(round(distance), site.name)
            if not record["within_fence"]
            else _("This punch needs a quick check.")
        )
        return _save(record, status, flags, _("Sent to HR for review. {0}").format(reason))

    return _save(record, status, flags, None, emp=emp)


def _same_phone_as_another_employee(employee, lat, lng, ip, user_agent, minutes=15):
    """
    True when a different employee punched within the last few minutes from the same connection, the same
    browser and the very same coordinates (to about 0.1 m). Two phones never report that, so it means one
    phone is being used for two people. Skipped when there is nothing to compare.
    """
    if not ip or not user_agent:
        return False
    since = add_to_date(now_datetime(), minutes=-minutes)
    return bool(
        frappe.db.sql(
            """
            SELECT name FROM `tabMobile Punch`
            WHERE employee != %s AND server_time >= %s AND coordinates_purged = 0 AND accuracy > 0
              AND ip_address = %s AND user_agent = %s
              AND ROUND(latitude, 6) = ROUND(%s, 6) AND ROUND(longitude, 6) = ROUND(%s, 6)
            LIMIT 1
            """,
            (employee, since, ip[:140], user_agent[:500], lat, lng),
        )
    )


def recent_history(credential):
    """What the employee did lately: their last punches and phone door unlocks. No coordinates."""
    passkey, new_count, regressed = _verify_assertion(credential, purpose="history")
    if regressed:
        raise config.MobilePunchError(config.GENERIC_FAILURE)
    frappe.db.set_value(
        "Employee Passkey",
        passkey.name,
        {"last_used": now_datetime(), "sign_count": max(new_count, passkey.sign_count or 0)},
        update_modified=False,
    )
    status = frappe.db.get_value("Employee", passkey.employee, ["status", "employee_name"], as_dict=True)
    if not status or status.status != "Active":
        raise config.MobilePunchError(_("Phone punching is not available for you. Ask HR."))
    punches = frappe.get_all(
        "Mobile Punch",
        filters={"employee": passkey.employee},
        fields=["server_time", "status", "site", "distance_m", "review_note", "request_reason"],
        order_by="server_time desc",
        limit=10,
    )
    doors = frappe.db.sql(
        """
        SELECT l.timestamp, l.status, IFNULL(NULLIF(d.phone_unlock_label, ''), l.device) AS door
        FROM `tabDoor Access Log` l LEFT JOIN `tabBiometric Device` d ON d.name = l.device
        WHERE l.employee = %s AND l.access_method = 'Mobile Passkey'
        ORDER BY l.timestamp DESC LIMIT 5
        """,
        passkey.employee,
        as_dict=True,
    )
    return {
        "ok": True,
        "employee_name": status.employee_name,
        "punches": [
            {
                "time": str(p.server_time),
                "status": p.status,
                "site": p.site,
                "distance_m": p.distance_m,
                "note": p.review_note,
                "no_gps": bool(p.request_reason),
            }
            for p in punches
        ],
        "doors": [{"time": str(d.timestamp), "status": d.status, "door": d.door} for d in doors],
    }


def request_without_gps(credential, reason, client_time=None, ip=None, user_agent=None, touch_points=None, ua_mobile=None):
    """
    GPS is not working: the employee still proves the phone with the passkey and says why. The request is
    saved as Pending Review for HR; nothing is accepted automatically.
    """
    if not config.is_enabled():
        raise config.MobilePunchError(_("Phone punching is not switched on."))
    if not config.get_setting("allow_no_gps_requests", 1):
        raise config.MobilePunchError(_("Punch requests without GPS are not allowed. Ask HR."))
    reason = (reason or "").strip()
    if len(reason) < 5:
        raise config.MobilePunchError(_("Please say briefly why GPS did not work."))

    passkey, new_count, regressed = _verify_assertion(credential, purpose="punch")
    employee = passkey.employee
    _check_employee(employee)
    now = now_datetime()
    updates = {"last_used": now, "sign_count": max(new_count, passkey.sign_count or 0)}
    if regressed:
        updates["flagged"] = 1
    frappe.db.set_value("Employee Passkey", passkey.name, updates, update_modified=False)

    limit = int(config.get_setting("max_no_gps_requests_per_day", 3))
    today = frappe.utils.getdate(now)
    used = frappe.db.count(
        "Mobile Punch",
        {"employee": employee, "flags_text": ["like", "%no_gps%"], "server_time": [">=", today]},
    )
    if used >= limit:
        raise config.MobilePunchError(_("You have sent the most requests allowed today. Ask HR."))

    flags = ["no_gps"]
    if geo.is_desktop_browser(user_agent, *geo.parse_device_hints(touch_points, ua_mobile)):
        flags.append("desktop_browser")
    if not passkey.last_used:
        flags.append("new_device")
    if regressed:
        flags.append("sign_count_regression")
    record = {
        "doctype": "Mobile Punch",
        "employee": employee,
        "server_time": now,
        "client_time": _client_time(client_time),
        "latitude": 0,
        "longitude": 0,
        "accuracy": 0,
        "within_fence": 0,
        "request_reason": reason[:500],
        "passkey": passkey.name,
        "ip_address": (ip or "")[:140],
        "user_agent": (user_agent or "")[:500],
    }
    return _save(record, "Pending Review", flags, _("Sent to HR for review. Your request was saved."))


def _client_time(value):
    """
    The phone's clock as a naive datetime in the SITE's timezone, the same kind as ``now_datetime()``.
    (The operating system's timezone is not the site's: a UTC server with a Dubai site is normal.)
    """
    if not value:
        return None
    try:
        dt = get_datetime(value)
        if dt.tzinfo:
            import pytz

            dt = dt.astimezone(pytz.timezone(frappe.utils.get_system_timezone())).replace(tzinfo=None)
        return dt
    except Exception:
        return None


def _save(record, status, flags, message, emp=None):
    """Insert the Mobile Punch; for Accepted also create the Employee Checkin."""
    doc = frappe.get_doc({**record, "status": status, "flags_text": ", ".join(flags)})
    doc.insert(ignore_permissions=True)
    if status == "Pending Review":
        alerts.notify_pending(doc)
        suspicious = [f for f in flags if f in SUSPICIOUS_FLAGS]
        if suspicious:
            activity.security(
                "Phone Punching",
                f"Punch held for review: {', '.join(suspicious)}",
                message=f"Flags: {', '.join(flags)}",
                severity="Warning",
                employee=doc.employee,
                reference_doctype="Mobile Punch",
                reference_name=doc.name,
            )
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
        source="Mobile",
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
        message = _("Your punch was saved but the attendance entry could not be created. HR has been told.")
        activity.problem("Phone Punching", "Mobile punch checkin failed", error=f"{doc.name}: {result}", employee=doc.employee, reference_doctype="Mobile Punch", reference_name=doc.name)
    elif duplicate:
        message = _("You already punched a moment ago, so this one was not counted again.")
    else:
        message = _("Punch recorded.")
    return {"message": message, "duplicate": duplicate, "result": result}

