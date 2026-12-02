# Copyright (c) 2026, NDV and contributors
# For license information, please see license.txt

import frappe
from frappe.model.document import Document
from frappe.utils import now_datetime


class BiometricActivityLog(Document):
    def validate(self):
        """Only the Resolved tick is meant to be changed by hand; stamp who and when."""
        if self.resolved and not self.resolved_on:
            self.resolved_by = frappe.session.user
            self.resolved_on = now_datetime()
        elif not self.resolved:
            self.resolved_by = None
            self.resolved_on = None
