# Copyright (c) 2026, NDV and contributors
# For license information, please see license.txt

"""
Attendance from checkins: the pieces HRMS leaves to each site.

HRMS runs "process auto attendance" every hour for each Shift Type that has Enable Auto Attendance on, but
it does nothing until the Shift Type's Last Sync of Checkin is set, and nothing in HRMS ever sets it. It also
needs every employee to have a shift (a Default Shift or a Shift Assignment) to group their punches into
days. This module covers both, and reports the situations where punches would silently never become
attendance.
"""

from datetime import datetime, time, timedelta

import frappe
from frappe.utils import get_datetime, getdate, now_datetime, today

from biometric_integration.biometric_integration import activity

SETTINGS = activity.SETTINGS

T_PATCHES = "Attendance customisations are not active"
T_NO_SHIFT_EMPLOYEES = "Active employees have no shift, so their punches are not turned into attendance"
T_NO_SHIFT_CHECKINS = "Punches without a shift are not turned into attendance"
T_STUCK = "Punches from finished days are still unprocessed"
HEALTH_TITLES = (T_PATCHES, T_NO_SHIFT_EMPLOYEES, T_NO_SHIFT_CHECKINS, T_STUCK)
STUCK_AFTER_DAYS = 2


def auto_shift_types():
    """Shift Types that HRMS builds attendance for."""
    return frappe.get_all("Shift Type", filters={"enable_auto_attendance": 1}, pluck="name")


def start_of_today():
    return datetime.combine(getdate(today()), time())


# ---- Last Sync of Checkin -----------------------------------------------------------------------


def advance_last_sync():
    """
    Hourly (so a missed night catches up): move Last Sync of Checkin to the start of today for every Shift
    Type with auto attendance on. Yesterday is then complete, so HRMS builds it once with all its punches;
    today's unfinished day waits. Only when the switch in Biometric Log Settings is on. Never moves it back.
    """
    if not activity.get_setting("advance_last_sync", 0):
        return []
    target = start_of_today()
    moved = []
    for name in auto_shift_types():
        row = frappe.db.get_value("Shift Type", name, ["process_attendance_after", "last_sync_of_checkin"], as_dict=True)
        if not row.process_attendance_after:
            continue
        current = get_datetime(row.last_sync_of_checkin) if row.last_sync_of_checkin else None
        if current and current >= target:
            continue
        frappe.db.set_value("Shift Type", name, "last_sync_of_checkin", target)
        frappe.clear_document_cache("Shift Type", name)
        activity.admin(
            "Attendance",
            f"Last Sync of Checkin moved to {target:%Y-%m-%d %H:%M} for {name}",
            message=f"It was {current or 'empty'}.",
            reference_doctype="Shift Type",
            reference_name=name,
        )
        moved.append(name)
    return moved


# ---- every employee needs a shift ---------------------------------------------------------------


def default_shift_for_new_employee(doc, method=None):
    """Employee before_insert: with exactly one auto attendance shift, a new employee without a shift gets it."""
    try:
        if doc.get("default_shift") or not activity.get_setting("default_shift_for_new_employees", 1):
            return
        shifts = auto_shift_types()
        if len(shifts) == 1:
            doc.default_shift = shifts[0]
    except Exception:
        pass  # never stop an employee from being created


def employees_without_shift():
    """Active employees (already joined) with neither a Default Shift nor a current Shift Assignment."""
    on = today()
    rows = frappe.db.sql(
        """
        SELECT name, employee_name FROM `tabEmployee`
        WHERE status = 'Active' AND (default_shift IS NULL OR default_shift = '')
          AND (date_of_joining IS NULL OR date_of_joining <= %s)
        ORDER BY name
        """,
        on,
        as_dict=True,
    )
    assigned = set(
        frappe.db.sql_list(
            """
            SELECT DISTINCT employee FROM `tabShift Assignment`
            WHERE docstatus = 1 AND status = 'Active' AND start_date <= %s AND (end_date IS NULL OR end_date >= %s)
            """,
            (on, on),
        )
    )
    return [row for row in rows if row.name not in assigned]


# ---- the daily check -----------------------------------------------------------------------------


def checkin_gaps():
    """(punches with no shift, punches with a shift from finished days still unprocessed)."""
    dates = [d for d in frappe.get_all("Shift Type", filters={"enable_auto_attendance": 1}, pluck="process_attendance_after") if d]
    if not dates:
        return 0, 0
    after = min(dates)
    unlinked = "(attendance IS NULL OR attendance = '') AND skip_auto_attendance = 0 AND time >= %s"
    no_shift = frappe.db.sql(
        f"SELECT COUNT(*) FROM `tabEmployee Checkin` WHERE (shift IS NULL OR shift = '') AND {unlinked} AND time < %s",
        (after, start_of_today()),
    )[0][0]
    stuck = frappe.db.sql(
        f"SELECT COUNT(*) FROM `tabEmployee Checkin` WHERE shift IS NOT NULL AND shift != '' AND {unlinked} AND time < %s",
        (after, now_datetime() - timedelta(days=STUCK_AFTER_DAYS)),
    )[0][0]
    return no_shift, stuck


def check_attendance_health():
    """
    Daily: report, once each, the situations that make punches silently never become attendance. Each is a
    single open Problem in the Activity Log that updates daily and closes itself when the cause is fixed.
    """
    if not auto_shift_types():
        for title in HEALTH_TITLES:
            activity.resolve_problem("Attendance", title)
        return {}

    found = {}
    from biometric_integration.biometric_integration import overrides

    import biometric_integration as package

    ok, missing = overrides.patches_active()
    reason = package.PATCH_ERROR
    if not ok or reason:
        found["patches"] = missing
        activity.problem_once(
            "Attendance",
            T_PATCHES,
            error="Attendance is being built the standard HRMS way: submitted straight away, no review flags, and "
            "punches marked as skipped on a failure.\nStill HRMS's own: " + (", ".join(missing) or "(none listed)") + (f"\nLoad error: {reason}" if reason else ""),
            notify=True,
        )
    else:
        activity.resolve_problem("Attendance", T_PATCHES)

    people = employees_without_shift()
    if people:
        found["employees"] = [p.name for p in people]
        listing = "\n".join(f"{p.name}  {p.employee_name or ''}" for p in people[:40]) + (f"\n… and {len(people) - 40} more" if len(people) > 40 else "")
        activity.problem_once(
            "Attendance",
            T_NO_SHIFT_EMPLOYEES,
            error=f"{len(people)} active employee(s) have no Default Shift and no current Shift Assignment:\n{listing}",
            notify=True,
        )
    else:
        activity.resolve_problem("Attendance", T_NO_SHIFT_EMPLOYEES)

    no_shift, stuck = checkin_gaps()
    for key, count, title, text in (
        ("no_shift_checkins", no_shift, T_NO_SHIFT_CHECKINS, "{n} punch(es) from before today have no shift, so the attendance job skips them. Give the employee a shift, then use Fetch Shifts on the Employee Checkin list."),
        ("stuck_checkins", stuck, T_STUCK, "{n} punch(es) older than " + str(STUCK_AFTER_DAYS) + " days are still not part of any attendance. Check the Activity Log for attendance errors on those days."),
    ):
        if count:
            found[key] = count
            activity.problem_once("Attendance", title, error=text.format(n=count))
        else:
            activity.resolve_problem("Attendance", title)
    return found
