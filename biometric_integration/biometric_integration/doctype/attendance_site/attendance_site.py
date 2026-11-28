# Copyright (c) 2026, NDV and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document


class AttendanceSite(Document):
    def validate(self):
        if not -90 <= (self.latitude or 0) <= 90 or not -180 <= (self.longitude or 0) <= 180:
            frappe.throw(_("Latitude must be between -90 and 90 and longitude between -180 and 180."))
        if (self.radius_m or 0) < 10:
            frappe.throw(_("Radius must be at least 10 metres."))
        if (self.max_accuracy_m or 0) < 5:
            frappe.throw(_("Worst GPS accuracy allowed must be at least 5 metres."))
        if self.restrict_employees and not self.employees:
            frappe.throw(_("Add at least one employee, or untick Only the Listed Employees."))
