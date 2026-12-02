# Copyright (c) 2026, NDV and contributors
# For license information, please see license.txt

"""
Remove the Biometric Manual Punch doctype. A forgotten punch is fixed on the Attendance itself now (with a
Review Reason), because a manual punch was ignored once the day already had attendance. Checkins that earlier
manual punches made are kept: they keep the Punch Source "Manual". If any manual punch records still exist the
doctype is left in place so nothing is lost; delete it by hand once they are no longer needed.
"""

import frappe

DOCTYPE = "Biometric Manual Punch"


def execute():
    if not frappe.db.exists("DocType", DOCTYPE):
        return
    if frappe.db.table_exists(DOCTYPE) and frappe.db.count(DOCTYPE):
        print(f"{DOCTYPE} still has records; left in place.")
        return
    frappe.delete_doc("DocType", DOCTYPE, force=True, ignore_permissions=True)
