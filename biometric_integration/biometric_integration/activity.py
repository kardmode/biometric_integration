# Copyright (c) 2026, NDV and contributors
# For license information, please see license.txt

"""
The Biometric Activity Log: one place for what went wrong (Problem), what matters for security
(Security) and who changed what (Admin). It replaces ``frappe.log_error`` for everything this app
catches on purpose; the Error Log is only the last resort if writing here fails.

Routine successes (every punch, every normal door grant, every terminal event) are NOT written here:
they stay in their own records (Employee Checkin, Door Access Log, Biometric Event Log, Mobile Punch).
Each entry here links to the record behind it.

``record`` never raises, so logging can never break the thing being logged.
"""

import frappe
from frappe.utils import add_days, now_datetime

LOG = "Biometric Activity Log"
SETTINGS = "Biometric Log Settings"
DEFAULT_RETENTION_DAYS = 365
MAX_MESSAGE_CHARS = 20000

AREAS = ("Events", "Doors", "Sync", "Phone Punching", "Alerts", "Import", "Attendance", "Settings")
KINDS = ("Problem", "Security", "Admin", "Info")
SEVERITIES = ("Info", "Warning", "Error")


def get_setting(fieldname, default):
    """A Biometric Log Settings value, or ``default`` while it has never been stored."""
    from biometric_integration.biometric_integration.mobile import config

    return config.get_single_setting(SETTINGS, fieldname, default)


def retention_days():
    """Days to keep entries: the setting (365 by default); 0 means keep everything; below 0 is the default."""
    days = int(get_setting("retention_days", DEFAULT_RETENTION_DAYS))
    return DEFAULT_RETENTION_DAYS if days < 0 else days


def record(
    area,
    kind,
    title,
    message=None,
    severity=None,
    employee=None,
    device=None,
    reference_doctype=None,
    reference_name=None,
    user=None,
    notify=False,
):
    """
    Write one entry and return its name, or None if it could not be written. Never raises.
    ``message`` is free text (a traceback for a Problem). ``severity`` defaults to Error for a Problem
    and Info for the rest.
    """
    try:
        if area not in AREAS:
            area = "Settings"
        if kind not in KINDS:
            kind = "Info"
        severity = severity if severity in SEVERITIES else ("Error" if kind == "Problem" else "Info")
        text = str(message) if message else ""
        if len(text) > MAX_MESSAGE_CHARS:
            text = "…" + text[-MAX_MESSAGE_CHARS:]
        doc = frappe.get_doc(
            {
                "doctype": LOG,
                "occurred_on": now_datetime(),
                "area": area,
                "kind": kind,
                "severity": severity,
                "title": str(title)[:140],
                "message": text,
                "employee": employee or None,
                "employee_name": (frappe.db.get_value("Employee", employee, "employee_name") if employee else None),
                "device": device or None,
                "reference_doctype": reference_doctype if reference_name else None,
                "reference_name": reference_name or None,
                "by_user": user or getattr(frappe.session, "user", None),
            }
        )
        try:
            doc.insert(ignore_permissions=True)
        except frappe.LinkValidationError:
            # An employee or device that no longer exists must not cost us the entry itself.
            doc.employee = doc.device = doc.reference_name = doc.reference_doctype = None
            doc.message = f"(some links were dropped: the record no longer exists)\n{doc.message or ''}"
            doc.insert(ignore_permissions=True)
        if notify:
            _tell_hr(doc)
        elif kind == "Problem" and area == "Sync":
            _tell_hr(doc, honour_setting=True)
        return doc.name
    except Exception:
        _last_resort(title, message)
        return None


def problem(area, title, error=None, **kwargs):
    """Something failed unexpectedly. ``error`` defaults to the current traceback."""
    return record(area, "Problem", title, message=error if error else frappe.get_traceback(), **kwargs)


def problem_once(area, title, error=None, notify=False, **kwargs):
    """
    A problem a daily check keeps finding: one open entry per title, updated each day, not a new one each time.
    HR is told only when it first appears.
    """
    try:
        existing = frappe.db.get_value(LOG, {"kind": "Problem", "area": area, "title": title, "resolved": 0}, "name")
        if existing:
            frappe.db.set_value(LOG, existing, {"message": str(error or "")[:MAX_MESSAGE_CHARS], "occurred_on": now_datetime()}, update_modified=False)
            return existing
    except Exception:
        pass
    return problem(area, title, error=error, notify=notify, **kwargs)


def resolve_problem(area, title):
    """The condition that raised a problem_once entry is gone: close it. Returns how many were closed."""
    names = frappe.get_all(LOG, filters={"kind": "Problem", "area": area, "title": title, "resolved": 0}, pluck="name")
    for name in names:
        frappe.db.set_value(
            LOG, name, {"resolved": 1, "resolved_by": "Administrator", "resolved_on": now_datetime()}, update_modified=False
        )
    return len(names)


def security(area, title, message=None, severity="Warning", **kwargs):
    return record(area, "Security", title, message=message, severity=severity, **kwargs)


def admin(area, title, message=None, **kwargs):
    return record(area, "Admin", title, message=message, severity="Info", **kwargs)


def _last_resort(title, message):
    """Our own log could not be written (for example the database is struggling): use the Error Log."""
    try:
        frappe.log_error(
            title="Biometric Activity Log write failed",
            message=f"{title}\n{message or ''}\n{frappe.get_traceback()}",
        )
    except Exception:
        pass


def _tell_hr(doc, honour_setting=False):
    """Bell notification to every enabled HR Manager. Sync problems follow their setting; others ask for it."""
    try:
        if honour_setting and not get_setting("notify_hr_on_sync_problem", 1):
            return
        from biometric_integration.biometric_integration.mobile import alerts

        label = "Sync problem" if doc.area == "Sync" else "Problem"
        for user in alerts.hr_recipients():
            alerts._log(user, f"{label}: {doc.title}", doc, document_type=LOG)
    except Exception:
        pass


# ---- changes made by people (Admin entries) -----------------------------------------------------

DEVICE_FIELDS = (
    "enabled", "enable_attendance", "enable_access_control", "ip", "port", "protocol", "username",
    "device_direction", "punch_cooldown_minutes", "door_type", "relay_control_type", "relay_pulse_seconds",
    "external_relay_ip", "external_relay_channel", "allow_all_active_employees", "enable_free_passage",
    "free_passage_shift", "allow_phone_unlock", "phone_unlock_label", "phone_unlock_latitude",
    "phone_unlock_longitude", "phone_unlock_radius_m", "phone_unlock_max_accuracy_m",
)  # no password

# doctype -> what to record. ``fields`` None means every editable field; ``tables`` maps a child table to
# the field that names its rows (the shift is compared too, when the rows have one).
WATCHED = {
    "Biometric Device": {
        "area": "Doors",
        "label": "Device",
        "fields": DEVICE_FIELDS,
        "tables": {
            "allowed_employees": "employee",
            "allowed_access_roles": "access_role",
            "remote_allowed_users": "user",
            "remote_allowed_roles": "role",
        },
        "title_field": "device_name",
    },
    "Attendance Site": {
        "area": "Phone Punching",
        "label": "Site",
        "fields": (
            "enabled", "latitude", "longitude", "radius_m", "max_accuracy_m", "out_of_fence_action",
            "restrict_employees",
        ),
        "tables": {"employees": "employee"},
        "title_field": "site_name",
    },
    "Mobile Punch Settings": {"area": "Settings", "label": "Mobile Punch Settings", "fields": None, "tables": {}},
    "Biometric Log Settings": {"area": "Settings", "label": "Biometric Log Settings", "fields": None, "tables": {}},
    "Employee Passkey": {
        "area": "Phone Punching",
        "label": "Device passkey",
        "fields": ("enabled", "device_label"),
        "tables": {},
        "title_field": "device_label",
        "log_create": False,  # enrolment is already a Security entry
    },
}


def _rows(doc, table, key):
    """The rows of a child table as sorted (name, shift) strings, for before/after comparison."""
    out = []
    for row in doc.get(table) or []:
        shift = row.get("access_shift") or ""
        out.append(f"{row.get(key)}" + (f" [{shift}]" if shift else ""))
    return sorted(out)


def changed_fields(doc, fields, tables=None):
    """(label, old, new) for each of ``fields`` and child ``tables`` that differs from before this save."""
    before = doc.get_doc_before_save()
    if not before:
        return []
    changes = []
    for fieldname in fields:
        old, new = before.get(fieldname), doc.get(fieldname)
        if (old or "") != (new or "") and not (old in (None, 0, "") and new in (None, 0, "")):
            changes.append((fieldname, old, new))
    for table, key in (tables or {}).items():
        old, new = _rows(before, table, key), _rows(doc, table, key)
        if old != new:
            changes.append((table, ", ".join(old), ", ".join(new)))
    return changes


def _editable_fields(doc):
    skip = set(frappe.model.no_value_fields)
    return [df.fieldname for df in doc.meta.fields if df.fieldtype not in skip and not df.read_only]


def log_changes(doc, area, label, fields, tables=None, title_field=None, create=True, employee=None):
    """
    Doc-event helper: write one Admin entry saying which of ``fields`` changed, or that the record was created.
    Fields are listed explicitly so secrets (a device password) are never read.
    """
    name = doc.get(title_field) if title_field else doc.name
    ref = {"reference_doctype": doc.doctype, "reference_name": doc.name}
    if doc.flags.in_insert:
        if not create:
            return None
        return admin(area, f"{label} created: {name}", employee=employee, **ref)
    changes = changed_fields(doc, fields, tables)
    if not changes:
        return None
    show = lambda value: value if value not in (None, "") else "(empty)"  # noqa: E731
    detail = "\n".join(f"{fieldname}: {show(old)} -> {show(new)}" for fieldname, old, new in changes)
    summary = ", ".join(fieldname for fieldname, _o, _n in changes)
    return admin(area, f"{label} changed: {name} ({summary})", message=detail, employee=employee, **ref)


def track_update(doc, method=None):
    """Doc event (on_update) for the watched doctypes."""
    if frappe.flags.in_install or frappe.flags.in_migrate or frappe.flags.in_patch:
        return
    cfg = WATCHED.get(doc.doctype)
    if not cfg:
        return
    fields = cfg["fields"] if cfg["fields"] is not None else _editable_fields(doc)
    log_changes(
        doc,
        cfg["area"],
        cfg["label"],
        fields,
        tables=cfg.get("tables"),
        title_field=cfg.get("title_field"),
        create=cfg.get("log_create", True),
        employee=doc.get("employee"),
    )


def track_delete(doc, method=None):
    """Doc event (on_trash) for the watched doctypes."""
    if frappe.flags.in_install or frappe.flags.in_migrate or frappe.flags.in_patch:
        return
    cfg = WATCHED.get(doc.doctype)
    if not cfg:
        return
    name = doc.get(cfg.get("title_field")) if cfg.get("title_field") else doc.name
    admin(cfg["area"], f"{cfg['label']} deleted: {name}", employee=doc.get("employee"))


# ---- housekeeping -------------------------------------------------------------------------------


def purge_old():
    """
    Daily: delete entries older than the retention setting. Unresolved Problems are kept, because
    deleting them would hide something nobody has dealt with. 0 days keeps everything.
    """
    days = retention_days()
    if not days:
        return 0
    cutoff = add_days(now_datetime(), -days)
    old = frappe.get_all(
        LOG,
        filters={"occurred_on": ["<", cutoff]},
        fields=["name", "kind", "resolved"],
        limit=5000,
    )
    doomed = [row.name for row in old if not (row.kind == "Problem" and not row.resolved)]
    for name in doomed:
        frappe.delete_doc(LOG, name, ignore_permissions=True, force=True)
    return len(doomed)


@frappe.whitelist(methods=["POST"])
def mark_resolved(names):
    """Mark Problem entries as resolved. HR Manager and System Manager only."""
    frappe.only_for(("HR Manager", "System Manager"))
    names = frappe.parse_json(names) if isinstance(names, str) else names
    done = 0
    for name in names or []:
        doc = frappe.get_doc(LOG, name)
        if doc.kind == "Problem" and not doc.resolved:
            doc.resolved = 1
            doc.save(ignore_permissions=True)
            done += 1
    return {"resolved": done}
