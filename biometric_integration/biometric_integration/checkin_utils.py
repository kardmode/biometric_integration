# Copyright (c) 2026, NDV and contributors
# For license information, please see license.txt

from datetime import timedelta

import frappe

EMPLOYEE_FIELDS = ["name", "employee_name", "attendance_device_id", "status"]

NOT_FOUND = "not_found"
AMBIGUOUS = "ambiguous"


def _pick(rows):
    """
    Choose one employee from candidate rows, or report why that is not possible.
    If several rows match, a single Active one wins (a reused device ID after someone left);
    anything else is ambiguous and must not be guessed.
    """
    if not rows:
        return None, NOT_FOUND
    if len(rows) == 1:
        return rows[0], None
    active = [r for r in rows if r.get("status") == "Active"]
    if len(active) == 1:
        return active[0], None
    return None, AMBIGUOUS


def resolve_employee(employee_id_or_device_id, strict=False, active_only=True):
    """
    Resolve an Employee from a device user ID / card number.

    Returns ``(employee, reason)``. ``employee`` is a dict with name, employee_name,
    attendance_device_id and status, or None; ``reason`` is "not_found" / "ambiguous" / None.
    An ambiguous match is never guessed.

    strict=True only uses attendance_device_id (exact, then leading-zero normalised).
    Use it for anything that opens a door. strict=False also allows matching on the
    Employee ID itself, for attendance data from devices that send it.
    """
    if not employee_id_or_device_id:
        return None, NOT_FOUND

    raw = str(employee_id_or_device_id).strip()
    if not raw:
        return None, NOT_FOUND

    stripped = raw.lstrip("0") or "0"
    status_clause = "AND status = 'Active'" if active_only else ""
    base_filters = {"status": "Active"} if active_only else {}

    # 1. Exact attendance_device_id
    rows = frappe.get_all(
        "Employee",
        filters={"attendance_device_id": raw, **base_filters},
        fields=EMPLOYEE_FIELDS,
        limit=5,
    )
    if rows:
        return _pick(rows)

    # 2. attendance_device_id with leading zeros normalised ('001' <-> '1')
    if raw.isdigit():
        rows = frappe.db.sql(
            f"""
            SELECT name, employee_name, attendance_device_id, status
            FROM `tabEmployee`
            WHERE attendance_device_id IS NOT NULL
              AND attendance_device_id != ''
              AND TRIM(LEADING '0' FROM attendance_device_id) = %s
              {status_clause}
            LIMIT 5
            """,
            (stripped,),
            as_dict=True,
        )
        if rows:
            return _pick(rows)

    if strict:
        return None, NOT_FOUND

    # 3. Exact Employee ID
    rows = frappe.get_all(
        "Employee",
        filters={"name": raw, **base_filters},
        fields=EMPLOYEE_FIELDS,
        limit=2,
    )
    if rows:
        return _pick(rows)

    # 4. Employee ID with separators removed ('NDVHREMP00001' <-> 'NDV-HR-EMP-00001')
    rows = frappe.db.sql(
        f"""
        SELECT name, employee_name, attendance_device_id, status
        FROM `tabEmployee`
        WHERE REPLACE(REPLACE(REPLACE(name, '-', ''), '/', ''), '_', '') = %s
          {status_clause}
        LIMIT 5
        """,
        (raw,),
        as_dict=True,
    )
    if rows:
        return _pick(rows)

    # 5. Numeric suffix of the Employee ID, exact only ('1' matches 'HR-EMP-00001',
    #    never 'HR-EMP-00011'); several matches are ambiguous, not guessed.
    if raw.isdigit():
        rows = frappe.db.sql(
            f"""
            SELECT name, employee_name, attendance_device_id, status
            FROM `tabEmployee`
            WHERE TRIM(LEADING '0' FROM SUBSTRING_INDEX(name, '-', -1)) = %s
              {status_clause}
            LIMIT 5
            """,
            (stripped,),
            as_dict=True,
        )
        if rows:
            return _pick(rows)

    return None, NOT_FOUND


def find_employee(employee_id_or_device_id, strict=False, active_only=True):
    """Resolve an Employee (see resolve_employee) and return only the employee, or None."""
    emp, _reason = resolve_employee(employee_id_or_device_id, strict=strict, active_only=active_only)
    return emp


def record_checkin(
    employee_id_or_device_id,
    punch_datetime,
    log_type=None,
    device_id=None,
    cooldown_minutes=5,
    employee=None,
):
    """
    Create an Employee Checkin and say what happened.

    Returns a dict ``{"status", "name", "message"}`` where status is one of
    "created", "duplicate" (debounced against an existing punch), "unknown_employee",
    "ambiguous_employee" or "error". Pass ``employee`` (a dict from resolve_employee) to
    skip the lookup when the caller already resolved it.
    """
    if not frappe.db.table_exists("Employee Checkin"):
        return {"status": "error", "name": None, "message": "Employee Checkin doctype is missing"}

    try:
        emp = employee
        if not emp:
            emp, reason = resolve_employee(employee_id_or_device_id)
            if not emp:
                if reason == AMBIGUOUS:
                    return {"status": "ambiguous_employee", "name": None,
                            "message": f"ID {employee_id_or_device_id} matches more than one Employee"}
                return {"status": "unknown_employee", "name": None,
                        "message": f"No active Employee with ID {employee_id_or_device_id}"}

        dt = frappe.utils.get_datetime(punch_datetime)
        if not dt:
            return {"status": "error", "name": None, "message": f"Invalid punch time {punch_datetime}"}
        punch_time_str = dt.strftime("%Y-%m-%d %H:%M:%S")

        cooldown = int(cooldown_minutes) if cooldown_minutes is not None else 5

        # Debounce: any checkin for this employee within +/- cooldown minutes
        if cooldown > 0:
            window = timedelta(minutes=cooldown)
            min_time = (dt - window).strftime("%Y-%m-%d %H:%M:%S")
            max_time = (dt + window).strftime("%Y-%m-%d %H:%M:%S")
            existing = frappe.db.sql(
                """
                SELECT name, time
                FROM `tabEmployee Checkin`
                WHERE employee = %s
                  AND time BETWEEN %s AND %s
                ORDER BY time DESC
                LIMIT 1
                """,
                (emp.get("name"), min_time, max_time),
                as_dict=True,
            )
            if existing:
                return {
                    "status": "duplicate",
                    "name": existing[0].name,
                    "message": f"Within {cooldown} min of {existing[0].name} ({existing[0].time})",
                }
        else:
            existing = frappe.db.exists("Employee Checkin", {"employee": emp.get("name"), "time": punch_time_str})
            if existing:
                return {"status": "duplicate", "name": existing, "message": f"Same-second punch {existing}"}

        checkin = frappe.new_doc("Employee Checkin")
        checkin.employee = emp.get("name")
        checkin.time = punch_time_str
        if log_type in ("IN", "OUT"):
            checkin.log_type = log_type
        if device_id:
            checkin.device_id = str(device_id)
        checkin.flags.ignore_permissions = True
        checkin.insert(ignore_permissions=True)

        return {"status": "created", "name": checkin.name, "message": f"Checkin {checkin.name} at {punch_time_str}"}

    except Exception:
        frappe.log_error(
            title="Biometric Checkin Error",
            message=f"Failed for {employee_id_or_device_id}:\n{frappe.get_traceback()}",
        )
        return {"status": "error", "name": None, "message": "Could not create checkin (see Error Log)"}


def create_employee_checkin(employee_id_or_device_id, punch_datetime, log_type=None, device_id=None, cooldown_minutes=5):
    """
    Create an Employee Checkin and return its name (the existing one for a debounced
    duplicate), or None when no checkin exists. Kept for the pull sync, manual punches
    and the UNIS importer; new code should use record_checkin.
    """
    result = record_checkin(
        employee_id_or_device_id,
        punch_datetime,
        log_type=log_type,
        device_id=device_id,
        cooldown_minutes=cooldown_minutes,
    )
    return result["name"] if result["status"] in ("created", "duplicate") else None
