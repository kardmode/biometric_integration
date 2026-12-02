# Copyright (c) 2026, NDV and contributors
# For license information, please see license.txt

import json
import frappe
from biometric_integration.biometric_integration import activity
from frappe import _
from frappe.utils import add_days, now_datetime, today
from biometric_integration.biometric_integration.access_log import log_door_event
from biometric_integration.biometric_integration.checkin_utils import AMBIGUOUS, resolve_employee
from biometric_integration.biometric_integration.event_codes import (  # noqa: F401  (classify_alarm_event re-exported)
    EMPLOYEE_KEYS,
    TIME_KEYS,
    classify_alarm_event,
    find_val as _find_val,
)
from biometric_integration.biometric_integration.events import (
    enqueue_event,
    get_device_by_token,
    get_request_token,
    process_event,
    store_event,
)


def _parse_xml_hikvision_event(xml_text):
    """Parses Hikvision XML event alert payload (EventNotificationAlert / AcsEvent)."""
    if not xml_text or not isinstance(xml_text, str) or "<" not in xml_text:
        return None
    try:
        import xml.etree.ElementTree as ET
        root = ET.fromstring(xml_text)
        for elem in root.iter():
            if '}' in elem.tag:
                elem.tag = elem.tag.split('}', 1)[1]

        emp_no = None
        for tag in ("employeeNoString", "employeeNo", "cardNo"):
            node = root.find(f".//{tag}")
            if node is not None and node.text:
                emp_no = node.text.strip()
                break

        time_str = None
        for tag in ("time", "dateTime"):
            node = root.find(f".//{tag}")
            if node is not None and node.text:
                time_str = node.text.strip()
                break

        dev_name = None
        for tag in ("deviceName", "devName", "devSerial", "macAddress"):
            node = root.find(f".//{tag}")
            if node is not None and node.text:
                dev_name = node.text.strip()
                break

        ip_addr = None
        for tag in ("ipAddress", "ip", "deviceIp"):
            node = root.find(f".//{tag}")
            if node is not None and node.text:
                ip_addr = node.text.strip()
                break

        mac_addr = None
        for tag in ("macAddress", "mac"):
            node = root.find(f".//{tag}")
            if node is not None and node.text:
                mac_addr = node.text.strip()
                break

        major_type = None
        for tag in ("majorEventType", "major"):
            node = root.find(f".//{tag}")
            if node is not None and node.text:
                try:
                    major_type = int(node.text.strip())
                    break
                except Exception:
                    pass

        sub_type = None
        for tag in ("subEventType", "minor"):
            node = root.find(f".//{tag}")
            if node is not None and node.text:
                try:
                    sub_type = int(node.text.strip())
                    break
                except Exception:
                    pass

        event_type = None
        for tag in ("eventType", "event"):
            node = root.find(f".//{tag}")
            if node is not None and node.text:
                event_type = node.text.strip()
                break

        event_desc = None
        for tag in ("eventDescription", "description"):
            node = root.find(f".//{tag}")
            if node is not None and node.text:
                event_desc = node.text.strip()
                break

        if (emp_no and time_str) or (time_str and (event_type or sub_type is not None or major_type is not None)) or (event_type or sub_type is not None):
            res = {
                "employeeNoString": emp_no,
                "time": time_str or now_datetime().isoformat(),
                "devName": dev_name or "Hikvision Terminal"
            }
            if major_type is not None:
                res["majorEventType"] = major_type
            if sub_type is not None:
                res["subEventType"] = sub_type
            if event_type:
                res["eventType"] = event_type
            if event_desc:
                res["eventDescription"] = event_desc
            if ip_addr:
                res["ipAddress"] = ip_addr
            if mac_addr:
                res["macAddress"] = mac_addr
            return res
    except Exception:
        pass
    return None


def _extract_device_info_from_xml(xml_text):
    """Extracts device metadata (ipAddress, macAddress, serialNumber, devName) from raw XML."""
    if not xml_text or not isinstance(xml_text, str) or "<" not in xml_text:
        return {}
    try:
        import xml.etree.ElementTree as ET
        root = ET.fromstring(xml_text)
        for elem in root.iter():
            if '}' in elem.tag:
                elem.tag = elem.tag.split('}', 1)[1]
        info = {}
        for tag, key in (
            ("ipAddress", "ip"),
            ("macAddress", "mac_address"),
            ("serialNumber", "device_serial_number"),
            ("subSerialNumber", "device_serial_number"),
            ("model", "model"),
            ("deviceID", "device_id"),
            ("deviceId", "device_id"),
            ("deviceName", "device_name"),
            ("devName", "device_name")
        ):
            node = root.find(f".//{tag}")
            if node is not None and node.text and node.text.strip():
                info[key] = node.text.strip()
        return info
    except Exception:
        return {}


def notify_security_alarm(device_name, status, details, timestamp, employee_name=None):
    """
    Sends a real-time UI notification and Notification Log alerts to managers.
    The permanent record of the alarm is the Door Access Log row written by the caller.
    """
    subject = f"[SECURITY ALARM] {status} at {device_name}"
    full_details = details
    if employee_name:
        full_details += f" (Subject: {employee_name})"

    try:
        frappe.publish_realtime(
            "biometric_security_alarm",
            {
                "title": f"SECURITY ALERT: {status}",
                "device": device_name,
                "status": status,
                "details": full_details,
                "timestamp": str(timestamp)
            }
        )
    except Exception:
        activity.problem("Alerts", "Security alarm realtime publish failed", device=device_name)

    try:
        if frappe.db.table_exists("Notification Log"):
            recipients = frappe.get_all(
                "Has Role",
                filters={"role": ["in", ["System Manager", "HR Manager"]], "parenttype": "User"},
                pluck="parent"
            )
            failed = []
            for user in set(recipients) - {"Administrator", "Guest"}:
                try:
                    notif = frappe.new_doc("Notification Log")
                    notif.for_user = user
                    notif.type = "Alert"
                    notif.subject = subject
                    notif.email_content = (
                        f"<b>Device:</b> {device_name}<br>"
                        f"<b>Status:</b> <span style='color:red;'><b>{status}</b></span><br>"
                        f"<b>Details:</b> {full_details}<br>"
                        f"<b>Timestamp:</b> {timestamp}"
                    )
                    notif.insert(ignore_permissions=True)
                except Exception:
                    failed.append(user)
            if failed:
                activity.problem(
                    "Alerts",
                    "Security alarm notification failed",
                    error=f"Could not notify: {', '.join(failed)}\n{subject}",
                    device=device_name,
                )
    except Exception:
        activity.problem("Alerts", "Security alarm notification failed", device=device_name)


def _enqueue_catch_up(device_name):
    """A device that was Offline just pushed an event: pull the events it buffered meanwhile."""
    try:
        frappe.enqueue(
            "biometric_integration.biometric_integration.doctype.biometric_device.biometric_device.sync_device_attendance",
            queue="long",
            timeout=900,
            device_name=device_name,
            from_date=add_days(today(), -1),
            enqueue_after_commit=True,
        )
    except Exception:
        activity.problem("Sync", "Biometric catch-up sync could not be queued", device=device_name)


@frappe.whitelist(allow_guest=True)
def hikvision_event_receiver():
    """
    Public webhook endpoint to receive real-time Hikvision event pushes (HTTP Listening / Alarm Host).
    Accepts JSON, XML, or multipart/form-data payloads from Hikvision MinMoe face terminals.
    """
    try:
        # Validate secret token and resolve Biometric Device
        matched_device = get_device_by_token(get_request_token())

        if not matched_device:
            frappe.local.response["http_status_code"] = 401
            return {"status": "error", "message": "Invalid or missing webhook token."}

        # Parse payload safely without triggering Werkzeug 415 on non-application/json content types
        events_data = None
        raw_text = None
        try:
            raw_text = frappe.request.get_data(as_text=True)
        except Exception:
            try:
                raw_text = frappe.request.data.decode("utf-8", errors="ignore") if frappe.request.data else ""
            except Exception:
                raw_text = ""

        # 1. Check form / multipart data
        if hasattr(frappe.request, "form") and frappe.request.form:
            for key, val in frappe.request.form.items():
                try:
                    events_data = json.loads(val)
                    break
                except Exception:
                    xml_ev = _parse_xml_hikvision_event(val)
                    if xml_ev:
                        events_data = [xml_ev]
                        break

        # 2. Check uploaded multipart files (Hikvision sends event json/xml as part 1)
        if not events_data and hasattr(frappe.request, "files") and frappe.request.files:
            for fname, fstorage in frappe.request.files.items():
                try:
                    fcontent = fstorage.read().decode("utf-8", errors="ignore")
                    fstorage.seek(0)
                    try:
                        events_data = json.loads(fcontent)
                        break
                    except Exception:
                        xml_ev = _parse_xml_hikvision_event(fcontent)
                        if xml_ev:
                            events_data = [xml_ev]
                            break
                except Exception:
                    pass

        # 3. Check raw body as JSON or XML
        if not events_data and raw_text:
            try:
                events_data = json.loads(raw_text)
            except Exception:
                xml_ev = _parse_xml_hikvision_event(raw_text)
                if xml_ev:
                    events_data = [xml_ev]

        # 4. Silent JSON getter fallback (never raises 415)
        if not events_data and hasattr(frappe.request, "get_json"):
            try:
                events_data = frappe.request.get_json(silent=True)
            except Exception:
                pass

        # Auto-track device local IP, MAC address, Serial Number, Model, and Device ID dynamically
        detected_ip = None
        detected_mac = None
        detected_serial = None
        detected_model = None
        detected_device_id = None

        if raw_text and "<" in raw_text:
            xml_meta = _extract_device_info_from_xml(raw_text)
            detected_ip = xml_meta.get("ip")
            detected_mac = xml_meta.get("mac_address")
            detected_serial = xml_meta.get("device_serial_number")
            detected_model = xml_meta.get("model")
            detected_device_id = xml_meta.get("device_id")

        if isinstance(events_data, dict):
            if not detected_ip:
                detected_ip = _find_val(events_data, ("ipAddress", "ip", "deviceIp"))
            if not detected_mac:
                detected_mac = _find_val(events_data, ("macAddress", "mac", "mac_address"))
            if not detected_serial:
                detected_serial = _find_val(events_data, ("serialNumber", "deviceSerial", "devSerial", "subSerialNumber"))
            if not detected_model:
                detected_model = _find_val(events_data, ("model", "deviceModel"))
            if not detected_device_id:
                detected_device_id = _find_val(events_data, ("deviceID", "deviceId", "devId"))
        elif isinstance(events_data, list) and events_data and isinstance(events_data[0], dict):
            if not detected_ip:
                detected_ip = _find_val(events_data[0], ("ipAddress", "ip", "deviceIp"))
            if not detected_mac:
                detected_mac = _find_val(events_data[0], ("macAddress", "mac", "mac_address"))
            if not detected_serial:
                detected_serial = _find_val(events_data[0], ("serialNumber", "deviceSerial", "devSerial", "subSerialNumber"))
            if not detected_model:
                detected_model = _find_val(events_data[0], ("model", "deviceModel"))
            if not detected_device_id:
                detected_device_id = _find_val(events_data[0], ("deviceID", "deviceId", "devId"))

        if not detected_ip and hasattr(frappe.request, "remote_addr"):
            detected_ip = frappe.request.remote_addr

        was_offline = matched_device.get("status") == "Offline"
        if matched_device and matched_device.get("name"):
            dev_updates = {}
            if detected_ip and str(detected_ip).strip() and str(detected_ip).strip() != (matched_device.get("ip") or ""):
                dev_updates["ip"] = str(detected_ip).strip()
                matched_device["ip"] = str(detected_ip).strip()

            if detected_mac and str(detected_mac).strip() and str(detected_mac).strip() != (matched_device.get("mac_address") or ""):
                dev_updates["mac_address"] = str(detected_mac).strip()
                matched_device["mac_address"] = str(detected_mac).strip()

            if detected_serial and str(detected_serial).strip() and str(detected_serial).strip() != (matched_device.get("device_serial_number") or ""):
                dev_updates["device_serial_number"] = str(detected_serial).strip()
                matched_device["device_serial_number"] = str(detected_serial).strip()

            if detected_model and str(detected_model).strip() and str(detected_model).strip() != (matched_device.get("model") or ""):
                dev_updates["model"] = str(detected_model).strip()
                matched_device["model"] = str(detected_model).strip()

            if detected_device_id and str(detected_device_id).strip() and str(detected_device_id).strip() != (matched_device.get("device_id") or ""):
                dev_updates["device_id"] = str(detected_device_id).strip()
                matched_device["device_id"] = str(detected_device_id).strip()

            dev_updates["status"] = "Online"
            dev_updates["last_sync"] = frappe.utils.now_datetime()

            try:
                frappe.db.set_value("Biometric Device", matched_device["name"], dev_updates, update_modified=False)
            except Exception:
                activity.problem("Events", "Biometric device status update failed", device=matched_device["name"])

            if was_offline:
                _enqueue_catch_up(matched_device["name"])

        # Silently acknowledge idle device heartbeats and system sensor events without creating error logs
        if isinstance(events_data, dict):
            event_type = str(events_data.get("eventType") or events_data.get("eventDescription") or "").lower()
            if "heartbeat" in event_type:
                return {
                    "statusCode": 1,
                    "statusString": "OK",
                    "subStatusCode": "ok",
                    "message": "Heartbeat acknowledged"
                }

            ace = events_data.get("AccessControllerEvent", {}) if isinstance(events_data.get("AccessControllerEvent"), dict) else events_data
            # majorEventType 1, 2, 3 without employee (e.g. system status, door sensor 80)
            if ace.get("majorEventType") in (1, 2, 3) and not _find_val(events_data, ("employeeNoString", "employeeNo", "cardNo", "employee_no")):
                # Check if this is a security alarm before acknowledging!
                if not classify_alarm_event(events_data):
                    return {
                        "statusCode": 1,
                        "statusString": "OK",
                        "subStatusCode": "ok",
                        "message": "System event acknowledged"
                    }

        if not events_data:
            frappe.local.response["http_status_code"] = 400
            return {"status": "error", "message": "No valid event payload found."}

        # Normalize events list
        event_list = []
        if isinstance(events_data, dict):
            if "InfoList" in events_data and isinstance(events_data["InfoList"], list):
                event_list.extend(events_data["InfoList"])
            elif "AcsEvent" in events_data and isinstance(events_data["AcsEvent"], dict):
                info_list = events_data["AcsEvent"].get("InfoList") or [events_data["AcsEvent"]]
                event_list.extend(info_list if isinstance(info_list, list) else [info_list])
            elif "AccessControllerEvent" in events_data and isinstance(events_data["AccessControllerEvent"], dict):
                sub = events_data["AccessControllerEvent"]
                if "dateTime" not in sub and "dateTime" in events_data:
                    sub["dateTime"] = events_data["dateTime"]
                if "deviceName" not in sub and "deviceName" in events_data:
                    sub["deviceName"] = events_data["deviceName"]
                event_list.append(sub)
            elif "events" in events_data and isinstance(events_data["events"], list):
                event_list.extend(events_data["events"])
            else:
                event_list.append(events_data)
        elif isinstance(events_data, list):
            event_list.extend(events_data)

        accepted = 0
        duplicates = 0
        for ev in event_list:
            if not isinstance(ev, dict):
                continue

            alarm_info = classify_alarm_event(ev)
            emp_no = _find_val(ev, EMPLOYEE_KEYS)
            event_timestamp = _find_val(ev, TIME_KEYS)

            if not alarm_info and not (emp_no and event_timestamp):
                # Not an attendance/access event. Keep a trace of access events (major 5)
                # that arrive without employee details; ignore other system noise.
                ace = ev.get("AccessControllerEvent") if isinstance(ev.get("AccessControllerEvent"), dict) else ev
                if ace.get("majorEventType") == 5:
                    store_event(matched_device, ev, status="Skipped",
                                result="Access event without employee ID or timestamp")
                continue

            # Store once (a re-sent event is ignored), then process.
            log_name = store_event(matched_device, ev)
            if not log_name:
                duplicates += 1
                continue
            accepted += 1

            if alarm_info:
                process_event(log_name)  # alarms are handled immediately
            else:
                enqueue_event(log_name)  # attendance / access runs in a background job

        # Hikvision expected response
        return {
            "statusCode": 1,
            "statusString": "OK",
            "subStatusCode": "ok",
            "processed": accepted,
            "duplicates": duplicates
        }

    except Exception as e:
        activity.problem("Events", "Biometric Webhook Error", error=f"Hikvision webhook processing failed: {str(e)}\n{frappe.get_traceback()}")
        frappe.local.response["http_status_code"] = 500
        return {"status": "error", "message": str(e)}


@frappe.whitelist(allow_guest=True)
def push():
    """Short endpoint alias for hardware terminals with character limits."""
    return hikvision_event_receiver()


# -------------------------------------------------------------------------
# Access Control & Smart Door / Shutter APIs
# -------------------------------------------------------------------------

@frappe.whitelist()
def unlock_access_door(door_name):
    """
    Triggers an unlock relay pulse on a Biometric / Access Device.
    Intended for mobile web / PWA 1-tap phone unlock by authorized users.
    """
    if frappe.session.user == "Guest":
        frappe.throw(_("Authentication required to unlock doors."), frappe.PermissionError)

    device_name = door_name
    if not frappe.db.exists("Biometric Device", device_name):
        dev = frappe.db.get_value("Biometric Device", {"device_name": door_name}, "name")
        if dev:
            device_name = dev
        else:
            frappe.throw(_("Device / Door {0} not found.").format(door_name))

    device = frappe.get_doc("Biometric Device", device_name)
    if not device.enable_access_control:
        frappe.throw(_("Door access control is not enabled on {0}.").format(device.device_name))

    if not device.is_user_authorized(user=frappe.session.user):
        frappe.throw(_("You are not authorized to unlock {0}.").format(device.device_name), frappe.PermissionError)

    return device.unlock_door(source="Mobile Web Button", user=frappe.session.user)


@frappe.whitelist()
def trigger_access_shutter(door_name):
    """
    Sends a momentary cycle pulse to a roller shutter or barrier gate.
    """
    return unlock_access_door(door_name)


def _authenticate_peripheral(requested=None):
    """
    Authenticate a Shelly / ESP32 / card-controller call with the device's webhook token
    (X-Webhook-Token header or ?token=). If a door/device name is also sent it must belong
    to the same device. Returns ``(device, None)`` or ``(None, error_response)``.
    """
    device = get_device_by_token(
        get_request_token(),
        fields=["name", "device_name", "enable_access_control", "relay_pulse_seconds"],
    )
    if not device:
        frappe.local.response["http_status_code"] = 401
        return None, {"status": "error", "message": "Invalid or missing device token."}
    if requested and requested not in (device.get("name"), device.get("device_name")):
        frappe.local.response["http_status_code"] = 403
        return None, {"status": "error", "message": "Token does not belong to this device."}
    return device, None


def _request_value(*names):
    """First non-empty value among query args / JSON body keys."""
    body = frappe.request.get_json(silent=True) or {}
    if not isinstance(body, dict):
        body = {}
    for name in names:
        val = frappe.request.args.get(name)
        if val in (None, ""):
            val = body.get(name)
        if val not in (None, ""):
            return val
    return None


@frappe.whitelist(allow_guest=True)
def door_sensor_webhook(door=None, device=None, state=None, event=None, channel=None):
    """
    Receives live door position sensor events from a Shelly (Plus / Pro / Gen 1)
    or ESP32 whenever a door or shutter physically opens or closes.
    Requires the device token (X-Webhook-Token header or ?token=).
    """
    requested = device or door or _request_value("device", "door")
    dev, error = _authenticate_peripheral(requested)
    if error:
        return error

    raw_state = state or _request_value("state", "status")
    is_open = str(raw_state).lower() in ["open", "1", "true", "opened", "on"]

    log_door_event(
        device=dev.name,
        status="Door Opened" if is_open else "Door Closed",
        access_method="Door Position Sensor",
        details=f"Sensor state changed to {'Open' if is_open else 'Closed'}",
    )

    return {
        "status": "success",
        "device": dev.name,
        "current_state": "Open" if is_open else "Closed"
    }


@frappe.whitelist(allow_guest=True)
def shelly_door_webhook(door=None, device=None, state=None, event=None, channel=None):
    """Backwards-compatible alias for door_sensor_webhook."""
    return door_sensor_webhook(door=door, device=device, state=state, event=event, channel=channel)


@frappe.whitelist(allow_guest=True)
def esp32_door_webhook(door=None, device=None, state=None, event=None, channel=None):
    """Alias for door_sensor_webhook used by ESP32 microcontrollers."""
    return door_sensor_webhook(door=door, device=device, state=state, event=event, channel=channel)


@frappe.whitelist(allow_guest=True)
def verify_card_access(door=None, device=None, card_id=None):
    """
    Called by an ESP32 or smart Wiegand controller when an employee taps an RFID keyfob or
    sticker at the reader. Returns the authorization decision.
    Requires the device token (X-Webhook-Token header or ?token=).
    """
    requested = device or door or _request_value("device", "door")
    dev, error = _authenticate_peripheral(requested)
    if error:
        return {"authorized": False, "message": error["message"]}

    tag_id = card_id or _request_value("card_id")
    if not tag_id:
        frappe.local.response["http_status_code"] = 400
        return {"authorized": False, "message": "Missing card_id"}

    device_doc = frappe.get_doc("Biometric Device", dev.name)
    if not device_doc.enable_access_control:
        return {"authorized": False, "message": "Door access control is not enabled on this device"}

    # Card numbers only ever match attendance_device_id; never guess from the Employee ID.
    emp_row, reason = resolve_employee(tag_id, strict=True, active_only=False)

    is_authorized = False
    deny_reason = "Unregistered Card"
    emp = None
    if emp_row:
        emp = frappe.get_doc("Employee", emp_row.name)
        if emp.status != "Active":
            deny_reason = "Inactive Employee"
        elif not device_doc.is_employee_physically_authorized(employee_doc=emp):
            deny_reason = f"Unauthorized: Employee {emp.employee_name} has no permission for this door"
        else:
            is_authorized = True
    elif reason == AMBIGUOUS:
        deny_reason = "Card matches more than one employee"

    pulse = float(getattr(device_doc, "relay_pulse_seconds", 3) or 3.0)

    log_door_event(
        device=device_doc.name,
        status="Granted" if is_authorized else "Denied",
        access_method="RFID Phone Sticker",
        details=f"Relay pulse: {pulse}s" if is_authorized else deny_reason,
        employee=emp.name if emp else None,
        employee_name=emp.employee_name if emp else "Unknown Cardholder",
        card_id=tag_id,
    )

    return {
        "authorized": is_authorized,
        "pulse_seconds": pulse if is_authorized else 0,
        "employee_name": emp.employee_name if emp else ""
    }


@frappe.whitelist()
def get_accessible_doors():
    """
    Returns only the devices/doors that the currently logged-in user is authorized to see
    and unlock on their mobile dashboard. Uses a fixed number of queries however many
    doors exist (it used to load every Biometric Device document in full).
    """
    if frappe.session.user == "Guest":
        return []

    from biometric_integration.biometric_integration.doctype.biometric_device.biometric_device import (
        check_remote_authorization,
    )

    user = frappe.session.user
    devices = frappe.get_all(
        "Biometric Device",
        filters={"enabled": 1, "enable_access_control": 1},
        fields=["name", "device_name", "door_type", "location", "relay_pulse_seconds"],
        order_by="device_name asc",
    )
    if not devices:
        return []

    names = [d.name for d in devices]
    user_roles = set(frappe.get_roles(user))

    user_rows, role_rows = {}, {}
    # Administrator / System Manager never need the child rows
    if user != "Administrator" and "System Manager" not in user_roles:
        for row in frappe.get_all(
            "Remote Door User",
            filters={"parent": ["in", names], "parenttype": "Biometric Device",
                     "parentfield": "remote_allowed_users", "user": user},
            fields=["parent", "user", "access_shift"],
        ):
            user_rows.setdefault(row.parent, []).append((row.user, row.access_shift))
        if user_roles:
            for row in frappe.get_all(
                "Access Door Role",
                filters={"parent": ["in", names], "parenttype": "Biometric Device",
                         "parentfield": "remote_allowed_roles", "role": ["in", list(user_roles)]},
                fields=["parent", "role", "access_shift"],
            ):
                role_rows.setdefault(row.parent, []).append((row.role, row.access_shift))

    authorized_doors = []
    for d in devices:
        allowed = check_remote_authorization(
            user, user_roles, user_rows.get(d.name, []), role_rows.get(d.name, [])
        )
        if allowed:
            authorized_doors.append({
                "name": d.name,
                "door_name": d.device_name,
                "door_type": d.door_type or "Maglock Door",
                "location": d.location or "Factory",
                "current_state": "Closed",
                "relay_pulse_seconds": d.relay_pulse_seconds or 3
            })

    return authorized_doors
