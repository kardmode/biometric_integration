# Copyright (c) 2026, NDV and contributors
# For license information, please see license.txt

import frappe

no_cache = 1


def get_context(context):
    context.no_cache = 1
    context.show_sidebar = False
    # Only a signed-in User has a CSRF token; guests punch with the passkey alone.
    logged_in = frappe.session.user != "Guest"
    context.logged_in = logged_in
    context.csrf_token = frappe.sessions.get_csrf_token() if logged_in else ""
    context.version = "4"

    # Same name and logo as the rest of the site
    website = frappe.get_cached_doc("Website Settings")
    context.brand_name = (
        website.app_name or frappe.db.get_single_value("System Settings", "app_name") or "Attendance"
    )
    context.brand_logo = website.app_logo or website.banner_image or ""
