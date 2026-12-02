# Copyright (c) 2026, NDV and contributors
# For license information, please see license.txt

"""
Remove the two reports that read the old Biometric Attendance Log, which no longer exists. Their files are gone
from the app, but a site that already synced them still has the Report records, which would fail when opened.
"""

import frappe

LEGACY_REPORTS = ("Biometric Monthly Report", "Biometric Manual Punch Report")


def execute():
    for name in LEGACY_REPORTS:
        if frappe.db.exists("Report", name):
            frappe.delete_doc("Report", name, force=True, ignore_permissions=True)
