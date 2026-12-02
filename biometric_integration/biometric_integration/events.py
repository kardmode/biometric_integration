# Copyright (c) 2026, NDV and contributors
# For license information, please see license.txt

"""
Event ingest and processing for pushed Hikvision events.

The webhook only parses the request and stores each event once in a Biometric Event Log
(unique on a key built from device + serial + time, so a re-sent event is ignored). The
attendance / door-log work then runs in a background job, and a scheduled job retries
anything left Pending or in Error.
"""

import hashlib
import hmac
import json

import frappe
from biometric_integration.biometric_integration import activity
from frappe.utils import add_days, add_to_date, now_datetime

from biometric_integration.biometric_integration.access_log import log_door_event
from biometric_integration.biometric_integration.checkin_utils import record_checkin, resolve_employee
from biometric_integration.biometric_integration.event_codes import (
    EMPLOYEE_KEYS,
    TIME_KEYS,
    classify_access_event,
    classify_alarm_event,
    find_val,
    get_sub_type,
    parse_event_time,
)

EVENT_LOG = "Biometric Event Log"
MAX_RETRIES = 3
RETENTION_DAYS = 90

DEVICE_FIELDS = [
    "name",
    "device_name",
    "device_direction",
    "punch_cooldown_minutes",
    "mac_address",
    "ip",
    "device_id",
    "device_serial_number",
    "model",
    "status",
    "enable_attendance",
    "enable_access_control",
    "webhook_secret_key",
]


def get_device_by_token(token, fields=None):
    """
    Return the enabled Biometric Device row whose webhook_secret_key equals ``token``, or None.
    The database match is case-insensitive, so the key is compared again exactly and in
    constant time.
    """
    if not token or not frappe.db.table_exists("Biometric Device"):
        return None
    token = str(token).strip()
    if not token:
        return None
    fields = list(fields or DEVICE_FIELDS)
    if "webhook_secret_key" not in fields:
        fields.append("webhook_secret_key")
    row = frappe.db.get_value(
        "Biometric Device", {"webhook_secret_key": token, "enabled": 1}, fields, as_dict=True
    )
    if not row or not hmac.compare_digest(str(row.get("webhook_secret_key") or ""), token):
        return None
    return row


def get_request_token():
    """The device token from the X-Webhook-Token header, else the ?token= query argument."""
    request = frappe.request
    return request.headers.get("X-Webhook-Token") or request.args.get("token")


def build_event_key(device_name, ev):
    """
    A stable key for an event. Uses the terminal's own event serial (``serialNo``) with the
    event time when present; otherwise falls back to time + employee + event codes.
    """
    ace = ev.get("AccessControllerEvent") if isinstance(ev.get("AccessControllerEvent"), dict) else ev
    serial = ace.get("serialNo") if isinstance(ace, dict) else None
    if serial is None:
        serial = find_val(ev, ("serialNo",))
    ts = find_val(ev, TIME_KEYS)
    if serial is not None:
        parts = [device_name, "s", serial, ts]
    else:
        parts = [device_name, "t", ts, find_val(ev, EMPLOYEE_KEYS), ace.get("majorEventType") if isinstance(ace, dict) else None, get_sub_type(ev)]
    return hashlib.sha1("|".join(str(p) for p in parts).encode("utf-8")).hexdigest()


def store_event(device, ev, status="Pending", result=None):
    """
    Store one event in the Event Log. Returns the log name, or None when the same event
    was already stored (a device re-send).
    """
    event_dt = parse_event_time(find_val(ev, TIME_KEYS))
    emp_no = find_val(ev, EMPLOYEE_KEYS)
    key = build_event_key(device["name"], ev)
    try:
        log = frappe.get_doc({
            "doctype": EVENT_LOG,
            "event_key": key,
            "device": device["name"],
            "event_time": event_dt,
            "employee_no": str(emp_no) if emp_no else None,
            "status": status,
            "result": result,
            "raw_event": json.dumps(ev, default=str),
        })
        log.insert(ignore_permissions=True)
        return log.name
    except (frappe.DuplicateEntryError, frappe.UniqueValidationError):
        return None


def enqueue_event(log_name):
    """Process an event in the background; fall back to inline if the queue is unavailable."""
    try:
        frappe.enqueue(
            "biometric_integration.biometric_integration.events.process_event",
            queue="short",
            log_name=log_name,
            enqueue_after_commit=True,
        )
    except Exception:
        activity.problem(
            "Events",
            "Biometric event could not be queued",
            error=f"{log_name}\n{frappe.get_traceback()}",
            reference_doctype=EVENT_LOG,
            reference_name=log_name,
        )
        process_event(log_name)


def _handle_event(ev, device):
    """
    Do the work for one event. Returns ``(status, result, employee_name_or_None)`` where
    status is Processed / Duplicate / Skipped.
    """
    dev_name = device.get("device_name") or device.get("name")
    emp_no = find_val(ev, EMPLOYEE_KEYS)
    event_ts = find_val(ev, TIME_KEYS)
    event_dt = parse_event_time(event_ts) or now_datetime()

    # Resolve the employee once. Left/inactive staff still resolve, so a denied scan or an
    # alarm shows a name; only the checkin needs an Active employee.
    emp, reason = resolve_employee(emp_no, active_only=False) if emp_no else (None, None)
    emp_id = emp.get("name") if emp else None
    emp_label = emp.get("employee_name") if emp else None

    alarm = classify_alarm_event(ev)
    if alarm:
        alarm_status, alarm_method, alarm_desc = alarm
        log_door_event(
            device=device["name"],
            status=alarm_status,
            access_method=alarm_method,
            details=f"{alarm_desc} on {dev_name}",
            employee=emp_id,
            employee_name=emp_label,
            card_id=emp_no,
            timestamp=event_dt,
        )
        # Imported here: api imports this module.
        from biometric_integration.biometric_integration.api import notify_security_alarm

        notify_security_alarm(
            device_name=dev_name,
            status=alarm_status,
            details=alarm_desc,
            timestamp=event_dt,
            employee_name=emp_label,
        )
        return "Processed", f"{alarm_status}: {alarm_desc}", emp_id

    if not emp_no or not event_ts:
        return "Skipped", "No employee ID or timestamp in event", None

    enable_att = device.get("enable_attendance")
    enable_att = True if enable_att is None else bool(int(enable_att))
    enable_acc = bool(int(device.get("enable_access_control") or 0))
    access = classify_access_event(ev)

    notes = []
    did_work = False
    duplicate = False

    if enable_att and not access["is_denied"]:
        if not emp:
            notes.append(
                f"ID {emp_no} matches more than one Employee" if reason == "ambiguous"
                else f"Unknown employee ID {emp_no}"
            )
        elif emp.get("status") != "Active":
            notes.append(f"Employee {emp_id} is {emp.get('status')}, no checkin created")
        else:
            direction = device.get("device_direction")
            res = record_checkin(
                emp_no,
                event_dt,
                log_type=direction if direction in ("IN", "OUT") else None,
                device_id=dev_name,
                cooldown_minutes=device.get("punch_cooldown_minutes") or 5,
                employee=emp,
                source="Biometric Device",
            )
            notes.append(res["message"])
            if res["status"] == "created":
                did_work = True
            elif res["status"] == "duplicate":
                duplicate = True
            elif res["status"] == "error":
                raise frappe.ValidationError(res["message"])
    elif access["is_denied"]:
        notes.append("Access denied event, no checkin")

    if enable_acc:
        log_door_event(
            device=device["name"],
            status=access["status"],
            access_method=access["method"],
            details=f"Authenticated at {dev_name} ({access['status']})",
            employee=emp_id,
            employee_name=emp_label,
            card_id=emp_no,
            timestamp=event_dt,
        )
        did_work = True

    result = "; ".join(notes)
    if did_work:
        return "Processed", result, emp_id
    if duplicate:
        return "Duplicate", result, emp_id
    return "Skipped", result or "Nothing to record for this device", emp_id


def process_event(log_name):
    """Process one stored event and record the outcome on its log. Safe to call again."""
    log = frappe.db.get_value(
        EVENT_LOG, log_name, ["name", "device", "status", "raw_event", "retry_count"], as_dict=True
    )
    if not log or log.status in ("Processed", "Duplicate", "Skipped"):
        return

    savepoint = "biometric_event"
    frappe.db.savepoint(savepoint)
    try:
        ev = json.loads(log.raw_event)
        device = frappe.db.get_value("Biometric Device", log.device, DEVICE_FIELDS, as_dict=True)
        if not device:
            status, result, emp = "Skipped", f"Device {log.device} no longer exists", None
        else:
            status, result, emp = _handle_event(ev, device)
        frappe.db.set_value(
            EVENT_LOG, log_name, {"status": status, "result": (result or "")[:1000], "employee": emp},
            update_modified=False,
        )
    except Exception:
        frappe.db.rollback(save_point=savepoint)
        frappe.db.set_value(
            EVENT_LOG,
            log_name,
            {
                "status": "Error",
                "result": frappe.get_traceback()[-1000:],
                "retry_count": (log.retry_count or 0) + 1,
            },
            update_modified=False,
        )
        activity.problem(
            "Events",
            "Biometric event processing failed",
            error=f"{log_name}\n{frappe.get_traceback()}",
            device=log.device,
            reference_doctype=EVENT_LOG,
            reference_name=log_name,
        )


def retry_pending_events():
    """Hourly: process events left Pending (queue was down) and retry Errors a few times."""
    cutoff = add_to_date(now_datetime(), minutes=-10)
    names = frappe.get_all(
        EVENT_LOG,
        filters=[
            ["creation", "<", cutoff],
            ["status", "in", ["Pending", "Error"]],
            ["retry_count", "<", MAX_RETRIES],
        ],
        pluck="name",
        order_by="creation asc",
        limit=500,
    )
    for name in names:
        process_event(name)
        frappe.db.commit()


def purge_old_events():
    """
    Daily: delete finished events older than the retention setting (Biometric Log Settings, 90 days by
    default, 0 keeps everything); keep Errors for review.
    """
    days = int(activity.get_setting("event_log_days", RETENTION_DAYS))
    if days <= 0:
        return
    cutoff = add_days(now_datetime(), -days)
    frappe.db.delete(
        EVENT_LOG,
        {"creation": ["<", cutoff], "status": ["in", ["Processed", "Duplicate", "Skipped"]]},
    )
