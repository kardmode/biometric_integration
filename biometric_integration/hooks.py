app_name = "biometric_integration"
app_title = "Biometric Integration"
app_publisher = "NDV"
app_description = "Seamlessly sync biometric attendance data with your system for accurate and automated tracking."
app_email = "ndvadalia1@gmail.com"
app_license = "mit"

# Apps
# ------------------

required_apps = ["erpnext", "hrms"]

# Each item in the list will be shown as an app in the apps page
add_to_apps_screen = [
	{
		"name": "biometric_integration",
		"logo": "/assets/biometric_integration/bio-icon-1.webp",
		"title": "Biometric Integration",
		"route": "/desk/biometric-integration",
		"has_permission": "erpnext.check_app_permission"
	}
]

# Includes in <head>
# ------------------

# include js, css files in header of desk.html
# app_include_css = "/assets/biometric_integration/css/biometric_integration.css"
# app_include_js = "/assets/biometric_integration/js/biometric_integration.js"

# include js, css files in header of web template
# web_include_css = "/assets/biometric_integration/css/biometric_integration.css"
# web_include_js = "/assets/biometric_integration/js/biometric_integration.js"

# include custom scss in every website theme (without file extension ".scss")
# website_theme_scss = "biometric_integration/public/scss/website"

# include js, css files in header of web form
# webform_include_js = {"doctype": "public/js/doctype.js"}
# webform_include_css = {"doctype": "public/css/doctype.css"}

# include js in page
# page_js = {"page" : "public/js/file.js"}

# include js in doctype views
doctype_js = {
    "Employee": "public/js/employee_biometric.js",
    "Mobile Punch": "public/js/mobile_punch.js",
    "Attendance Site": "public/js/attendance_site.js",
    "Employee Passkey": "public/js/employee_passkey.js"
}
doctype_list_js = {
    "Mobile Punch": ["public/js/mobile_punch.js", "public/js/mobile_punch_list.js"],
    "Biometric Activity Log": "public/js/biometric_activity_log_list.js",
    "Employee Passkey": "public/js/employee_passkey_list.js"
}

# A log entry must never stop the employee or device it mentions from being deleted.
ignore_links_on_delete = ["Biometric Activity Log"]
# doctype_tree_js = {"doctype" : "public/js/doctype_tree.js"}
# doctype_calendar_js = {"doctype" : "public/js/doctype_calendar.js"}

# Svg Icons
# ------------------
# include app icons in desk
# app_include_icons = "biometric_integration/public/icons.svg"

# Home Pages
# ----------

# application home page (will override Website Settings)
# home_page = "login"

# website user home page (by Role)
# role_home_page = {
# 	"Role": "home_page"
# }

# Generators
# ----------

# automatically create page for each record of this doctype
# website_generators = ["Web Page"]

# Jinja
# ----------

# add methods and filters to jinja environment
# jinja = {
# 	"methods": "biometric_integration.utils.jinja_methods",
# 	"filters": "biometric_integration.utils.jinja_filters"
# }

# Installation
# ------------

# before_install = "biometric_integration.install.before_install"
# after_install = "biometric_integration.install.after_install"
after_migrate = [
    "biometric_integration.biometric_integration.setup.setup_custom_fields",
    "biometric_integration.biometric_integration.mobile.config.fill_missing_defaults",
    "biometric_integration.biometric_integration.checkin_utils.backfill_punch_source",
]

# Uninstallation
# ------------

# before_uninstall = "biometric_integration.uninstall.before_uninstall"
# after_uninstall = "biometric_integration.uninstall.after_uninstall"

# Integration Setup
# ------------------
# To set up dependencies/integrations with other apps
# Name of the app being installed is passed as an argument

# before_app_install = "biometric_integration.utils.before_app_install"
# after_app_install = "biometric_integration.utils.after_app_install"

# Integration Cleanup
# -------------------
# To clean up dependencies/integrations with other apps
# Name of the app being uninstalled is passed as an argument

# before_app_uninstall = "biometric_integration.utils.before_app_uninstall"
# after_app_uninstall = "biometric_integration.utils.after_app_uninstall"

# Desk Notifications
# ------------------
# See frappe.core.notifications.get_notification_config

# notification_config = "biometric_integration.notifications.get_notification_config"

# Permissions
# -----------
# Permissions evaluated in scripted ways

# permission_query_conditions = {
# 	"Event": "frappe.desk.doctype.event.event.get_permission_query_conditions",
# }
#
# has_permission = {
# 	"Event": "frappe.desk.doctype.event.event.has_permission",
# }

# DocType Class
# ---------------
# Override standard doctype classes

override_doctype_class = {
	"Attendance": "biometric_integration.biometric_integration.custom_attendance.CustomAttendance"
}

# Document Events
# ---------------
# Hook on document methods and events

doc_events = {
    "Employee": {
        "before_insert": "biometric_integration.biometric_integration.shifts.default_shift_for_new_employee",
        "validate": "biometric_integration.biometric_integration.employee_sync.validate_employee_access_roles",
        "on_update": [
            "biometric_integration.biometric_integration.employee_sync.on_employee_update",
            "biometric_integration.biometric_integration.mobile.maintenance.revoke_on_employee_update"
        ],
        "on_trash": "biometric_integration.biometric_integration.employee_sync.on_employee_trash"
    },
    "Biometric Manual Punch": {
        "on_trash": "biometric_integration.biometric_integration.doctype.biometric_manual_punch.biometric_manual_punch.delete_manual_punch"
    },
    "Biometric Device": {
        "on_update": "biometric_integration.biometric_integration.activity.track_update",
        "on_trash": "biometric_integration.biometric_integration.activity.track_delete"
    },
    "Attendance Site": {
        "on_update": "biometric_integration.biometric_integration.activity.track_update",
        "on_trash": "biometric_integration.biometric_integration.activity.track_delete"
    },
    "Employee Passkey": {
        "on_update": "biometric_integration.biometric_integration.activity.track_update",
        "on_trash": "biometric_integration.biometric_integration.activity.track_delete"
    },
    "Mobile Punch Settings": {
        "on_update": "biometric_integration.biometric_integration.activity.track_update"
    },
    "Biometric Log Settings": {
        "on_update": "biometric_integration.biometric_integration.activity.track_update"
    },
    "Attendance": {
        "before_validate": "biometric_integration.biometric_integration.attendance_hooks.before_validate_attendance"
    },
    "Salary Slip": {
        "validate": "biometric_integration.biometric_integration.attendance_hooks.validate_salary_slip"
    }
}

# doc_events = {
# 	"*": {
# 		"on_update": "method",
# 		"on_cancel": "method",
# 		"on_trash": "method"
# 	}
# }

# Scheduled Tasks
# ---------------
scheduler_events = {
    "cron": {
        # Every day. "0-2,4-6" skipped Wednesday (cron: 0 = Sunday, 3 = Wednesday).
        "15 8 * * *": [
            "biometric_integration.biometric_integration.doctype.biometric_device.biometric_device.sync_recent_for_all_devices"
        ]
    },
    "hourly": [
        "biometric_integration.biometric_integration.doctype.biometric_visitor_pass.biometric_visitor_pass.expire_old_visitor_passes",
        "biometric_integration.biometric_integration.events.retry_pending_events",
        "biometric_integration.biometric_integration.shifts.advance_last_sync"
    ],
    "daily": [
        "biometric_integration.biometric_integration.employee_sync.revoke_departed_employees",
        "biometric_integration.biometric_integration.events.purge_old_events",
        "biometric_integration.biometric_integration.mobile.maintenance.revoke_inactive_passkeys",
        "biometric_integration.biometric_integration.mobile.maintenance.purge_old_coordinates",
        "biometric_integration.biometric_integration.mobile.alerts.door_digest",
        "biometric_integration.biometric_integration.activity.purge_old",
        "biometric_integration.biometric_integration.retention.purge_all",
        "biometric_integration.biometric_integration.shifts.check_attendance_health"
    ]
}
# 	"all": [
# 		"biometric_integration.tasks.all"
# 	],
# 	"daily": [
# 		"biometric_integration.tasks.daily"
# 	],
# 	"hourly": [
# 		"biometric_integration.tasks.hourly"
# 	],
# 	"weekly": [
# 		"biometric_integration.tasks.weekly"
# 	],
# 	"monthly": [
# 		"biometric_integration.tasks.monthly"
# 	],
# }

# Testing
# -------

# before_tests = "biometric_integration.install.before_tests"

# Overriding Methods
# ------------------------------
#
# override_whitelisted_methods = {
# 	"frappe.desk.doctype.event.event.get_events": "biometric_integration.event.get_events"
# }
#
# each overriding function accepts a `data` argument;
# generated from the base implementation of the doctype dashboard,
# along with any modifications made in other Frappe apps
# override_doctype_dashboards = {
# 	"Task": "biometric_integration.task.get_dashboard_data"
# }

# exempt linked doctypes from being automatically cancelled
#
# auto_cancel_exempted_doctypes = ["Auto Repeat"]

# Ignore links to specified DocTypes when deleting documents
# -----------------------------------------------------------

# ignore_links_on_delete = ["Communication", "ToDo"]

# Request Events
# ----------------
# before_request = ["biometric_integration.utils.before_request"]
# after_request = ["biometric_integration.utils.after_request"]

# Job Events
# ----------
# before_job = ["biometric_integration.utils.before_job"]
# after_job = ["biometric_integration.utils.after_job"]

# User Data Protection
# --------------------

# user_data_fields = [
# 	{
# 		"doctype": "{doctype_1}",
# 		"filter_by": "{filter_by}",
# 		"redact_fields": ["{field_1}", "{field_2}"],
# 		"partial": 1,
# 	},
# 	{
# 		"doctype": "{doctype_2}",
# 		"filter_by": "{filter_by}",
# 		"partial": 1,
# 	},
# 	{
# 		"doctype": "{doctype_3}",
# 		"strict": False,
# 	},
# 	{
# 		"doctype": "{doctype_4}"
# 	}
# ]

# Authentication and authorization
# --------------------------------

# auth_hooks = [
# 	"biometric_integration.auth.validate"
# ]

# Automatically update python controller files with type annotations for this app.
# export_python_type_annotations = True

# default_log_clearing_doctypes = {
# 	"Logging DocType Name": 30  # days to retain logs
# }
