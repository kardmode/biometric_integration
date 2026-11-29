# Copyright (c) 2026, NDV and contributors
# For license information, please see license.txt

import frappe
from frappe import _


def execute(filters=None):
    filters = frappe._dict(filters or {})
    per_day = filters.get("group_by") == "Employee and Day"
    return get_columns(per_day), get_data(filters, per_day)


def get_columns(per_day):
    columns = []
    if per_day:
        columns.append({"label": _("Date"), "fieldname": "day", "fieldtype": "Date", "width": 100})
    columns += [
        {"label": _("Employee"), "fieldname": "employee", "fieldtype": "Link", "options": "Employee", "width": 110},
        {"label": _("Name"), "fieldname": "employee_name", "fieldtype": "Data", "width": 170},
        {"label": _("Punches"), "fieldname": "total", "fieldtype": "Int", "width": 80},
        {"label": _("Accepted"), "fieldname": "accepted", "fieldtype": "Int", "width": 85},
        {"label": _("Pending Review"), "fieldname": "pending", "fieldtype": "Int", "width": 110},
        {"label": _("Rejected"), "fieldname": "rejected", "fieldtype": "Int", "width": 85},
        {"label": _("Outside Fence"), "fieldname": "outside", "fieldtype": "Int", "width": 105},
        {"label": _("Flagged"), "fieldname": "flagged", "fieldtype": "Int", "width": 80},
        {"label": _("First"), "fieldname": "first_time", "fieldtype": "Time", "width": 80},
        {"label": _("Last"), "fieldname": "last_time", "fieldtype": "Time", "width": 80},
    ]
    return columns


def get_data(filters, per_day):
    conditions = ["mp.server_time >= %(from_date)s", "mp.server_time < DATE_ADD(%(to_date)s, INTERVAL 1 DAY)"]
    values = {"from_date": filters.get("from_date"), "to_date": filters.get("to_date")}
    if filters.get("employee"):
        conditions.append("mp.employee = %(employee)s")
        values["employee"] = filters.employee
    if filters.get("site"):
        conditions.append("mp.site = %(site)s")
        values["site"] = filters.site
    day = "DATE(mp.server_time) AS day," if per_day else ""
    group = "mp.employee, DATE(mp.server_time)" if per_day else "mp.employee"
    order = "day, mp.employee" if per_day else "mp.employee"
    return frappe.db.sql(
        f"""
        SELECT {day}
            mp.employee, emp.employee_name,
            COUNT(*) AS total,
            SUM(mp.status = 'Accepted') AS accepted,
            SUM(mp.status = 'Pending Review') AS pending,
            SUM(mp.status = 'Rejected') AS rejected,
            SUM(mp.within_fence = 0) AS outside,
            SUM(IFNULL(mp.flags_text, '') != '') AS flagged,
            MIN(TIME(mp.server_time)) AS first_time,
            MAX(TIME(mp.server_time)) AS last_time
        FROM `tabMobile Punch` mp
        LEFT JOIN `tabEmployee` emp ON emp.name = mp.employee
        WHERE {" AND ".join(conditions)}
        GROUP BY {group}
        ORDER BY {order}
        """,
        values,
        as_dict=True,
    )
