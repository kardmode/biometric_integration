# Copyright (c) 2026, NDV and contributors
# For license information, please see license.txt

import json

import frappe
from frappe import _

from biometric_integration.biometric_integration.mobile import config, i18n

no_cache = 1


def get_context(context):
    # the phone picks its language with ?lang=; Frappe then answers _() in that language
    lang = (frappe.form_dict.get("lang") or "en").strip().lower()
    lang = lang if lang in config.LANGUAGES else "en"
    frappe.local.lang = lang
    context.lang = lang
    context.dir = "rtl" if lang in ("ar", "ur") else "ltr"
    context.i18n_json = json.dumps({s: _(s) for s in i18n.CLIENT_STRINGS}, ensure_ascii=False).replace("</", "<\\/")
    context.no_cache = 1
    context.show_sidebar = False
    # Only a signed-in User has a CSRF token; guests punch with the passkey alone.
    logged_in = frappe.session.user != "Guest"
    context.logged_in = logged_in
    context.csrf_token = frappe.sessions.get_csrf_token() if logged_in else ""
    context.version = "8"

    # Same name and logo as the rest of the site
    website = frappe.get_cached_doc("Website Settings")
    context.brand_name = (
        website.app_name or frappe.db.get_single_value("System Settings", "app_name") or "Attendance"
    )
    context.brand_logo = website.app_logo or website.banner_image or ""
