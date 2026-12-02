# Copyright (c) 2026, NDV and contributors
# For license information, please see license.txt

from datetime import datetime, time, timedelta
import frappe
from biometric_integration.biometric_integration import activity
from frappe import _
from frappe.utils import get_datetime, get_time, getdate

import hrms.hr.doctype.attendance.attendance as att
import hrms.hr.doctype.employee_checkin.employee_checkin as ec
import hrms.hr.doctype.shift_type.shift_type as st

# The empty record the Shift Type job drafts for a day with no punches carries our own marker (the Attendance
# field custom_auto_absent), which is how we tell it (punches may replace it) from one HR or an import entered.
# Records drafted before the marker existed are recognised by the comment HRMS leaves on them (English sites).
AUTOMATIC_ABSENT_COMMENT = "Employee was marked Absent due to missing%"
WAS_ABSENT_NOTE = "Was Absent (no checkins); updated from punches"
DIFFERENCE_TITLE = "Punches differ from the attendance already recorded"
DEFAULT_TOLERANCE_MINUTES = 30


def _day_bounds(attendance_date):
	start = datetime.combine(getdate(attendance_date), time())
	return start, start + timedelta(days=1)


def has_unprocessed_punches(employee, attendance_date):
	"""
	True when the employee has a punch on that day that has not been used for attendance yet: a checkin with
	no attendance, or a mobile punch still waiting for HR's review. Such a day must not be marked Absent: the
	punches will turn into attendance once they are processed or approved.
	"""
	try:
		start, end = _day_bounds(attendance_date)
		if frappe.db.sql(
			"""select name from `tabEmployee Checkin`
			where employee = %s and ifnull(attendance, '') = '' and skip_auto_attendance = 0
			and ((time >= %s and time < %s) or (shift_start >= %s and shift_start < %s)) limit 1""",
			(employee, start, end, start, end),
		):
			return True
		return bool(
			frappe.get_all(
				"Mobile Punch",
				filters=[
					["employee", "=", employee],
					["status", "=", "Pending Review"],
					["server_time", ">=", start],
					["server_time", "<", end],
				],
				limit=1,
			)
		)
	except Exception:
		return False


def _existing_attendance(employee, attendance_date):
	return frappe.db.get_value(
		"Attendance",
		{"employee": employee, "attendance_date": attendance_date, "docstatus": ["<", 2]},
		["name", "docstatus", "status", "custom_review_status", "custom_review_reason", "custom_arrival_time", "custom_departure_time"],
		as_dict=True,
	)


def _has_marker():
	"""The marker field exists once the app has been migrated."""
	return frappe.db.has_column("Attendance", "custom_auto_absent")


def _is_automatic_placeholder(existing):
	"""
	A draft the Shift Type job made for a day with no punches, not yet touched: an Absent, or on a weekend or
	holiday a Present with 0 hours (the site turns those into Present). It carries our marker (or, if made before
	the marker existed, HRMS's comment), and its arrival and departure are still 00:00. A draft HR has verified or
	edited is not one.
	"""
	if existing.docstatus != 0 or existing.status not in ("Absent", "Present"):
		return False
	if existing.custom_review_status == "Verified":
		return False
	for value in (existing.custom_arrival_time, existing.custom_departure_time):
		if value and str(value).split(".")[0] not in ("0:00:00", "00:00:00"):
			return False
	if _has_marker() and frappe.db.get_value("Attendance", existing.name, "custom_auto_absent"):
		return True
	return bool(
		frappe.db.exists(
			"Comment",
			{
				"reference_doctype": "Attendance",
				"reference_name": existing.name,
				"comment_type": "Comment",
				"content": ["like", AUTOMATIC_ABSENT_COMMENT],
			},
		)
	)


def _minutes(value):
	value = get_time(value)
	return value.hour * 60 + value.minute


def _differences(existing, in_time, out_time, tolerance):
	"""What differs between the attendance on record and the punches, beyond the tolerance (minutes)."""
	if existing.status in ("Absent", "On Leave"):
		return [_("The attendance is {0}, but there are punches on this day.").format(existing.status)]
	lines = []
	for label, recorded, punch in (
		(_("Arrival"), existing.custom_arrival_time, in_time),
		(_("Departure"), existing.custom_departure_time, out_time),
	):
		if not recorded or not punch:
			continue
		recorded_text = str(recorded).split(".")[0]
		if recorded_text in ("0:00:00", "00:00:00"):
			continue
		gap = _minutes(punch) - _minutes(recorded)
		if abs(gap) > tolerance:
			lines.append(
				_("{0}: attendance {1}, punches {2} ({3} min {4})").format(
					label,
					get_time(recorded).strftime("%H:%M"),
					get_time(punch).strftime("%H:%M"),
					abs(gap),
					_("later") if gap > 0 else _("earlier"),
				)
			)
	return lines


def adopt_punches(log_names, existing, attendance_date, in_time, out_time):
	"""
	The day already has attendance (imported, entered by hand, or processed early for payroll). It wins: the
	punches are linked to it so they are not processed again, and the attendance is not changed. Only when the
	punches disagree beyond the tolerance (Biometric Log Settings) is one entry left in the Activity Log, so HR
	can correct the attendance after payroll if they want to.
	"""
	ec.update_attendance_in_checkins(log_names, existing.name)
	try:
		tolerance = int(activity.get_setting("reconcile_tolerance_minutes", DEFAULT_TOLERANCE_MINUTES) or 0)
		lines = _differences(existing, in_time, out_time, tolerance)
		if lines:
			employee = frappe.db.get_value("Attendance", existing.name, "employee")
			activity.record(
				"Attendance",
				"Info",
				DIFFERENCE_TITLE,
				message="{0}\n{1}".format(getdate(attendance_date), "\n".join(lines)),
				severity="Warning",
				employee=employee,
				reference_doctype="Attendance",
				reference_name=existing.name,
			)
	except Exception:
		activity.problem("Attendance", "Could not compare punches with the attendance on record")
	return None


def custom_handle_attendance_exception(log_names: list, error_message: str):
	"""
	Replaces standard handle_attendance_exception.
	CRITICAL FIX: Standard HRMS calls skip_attendance_in_checkins(), permanently
	setting skip_auto_attendance = 1 on logs whenever validation fails.
	Our version NEVER sets skip_auto_attendance = 1 so checkin logs are preserved
	for review and subsequent re-processing!
	"""
	frappe.db.rollback(save_point="attendance_creation")
	frappe.clear_messages()
	# DO NOT call skip_attendance_in_checkins(log_names)!
	ec.add_comment_in_checkins(log_names, error_message)
	activity.problem(
		"Attendance",
		"Auto Attendance Error (Checkins NOT Skipped)",
		error=f"Error: {error_message}\nCheckin Logs: {', '.join(log_names)}",
	)


def custom_mark_attendance_and_link_log(
	logs,
	attendance_status,
	attendance_date,
	working_hours=None,
	late_entry=False,
	early_exit=False,
	in_time=None,
	out_time=None,
	shift=None,
):
	"""
	Replaces standard mark_attendance_and_link_log:
	1. Calls .save() instead of .submit() so Attendance stays as editable Draft (docstatus = 0).
	2. Flags missing checkouts/checkins with custom_review_status = 'Must Check'.
	3. Never permanently locks out logs on error.
	"""
	log_names = [x.name for x in logs]
	employee = logs[0].employee

	if attendance_status == "Skip":
		ec.skip_attendance_in_checkins(log_names)
		return None

	elif attendance_status in ("Present", "Absent", "Half Day"):
		# The day may already have attendance. An Absent the job drafted itself is replaced by the punches;
		# anything else (imported, entered by hand, processed early for payroll) wins and keeps its figures.
		replacing = None
		was_absent = False
		existing = _existing_attendance(employee, attendance_date)
		if existing:
			if _is_automatic_placeholder(existing):
				replacing = existing.name
				was_absent = existing.status == "Absent"
			else:
				return adopt_punches(log_names, existing, attendance_date, in_time, out_time)

		try:
			frappe.db.savepoint("attendance_creation")
			if replacing:
				# Inside the savepoint: if the new attendance cannot be saved, the Absent comes back.
				frappe.delete_doc("Attendance", replacing, force=True, ignore_permissions=True)
				# Deleting the last number of a series hands it out again, so the old comment would end up on the
				# new attendance and still say "marked Absent".
				frappe.db.delete(
					"Comment",
					{"reference_doctype": "Attendance", "reference_name": replacing, "content": ["like", AUTOMATIC_ABSENT_COMMENT]},
				)
			attendance = frappe.new_doc("Attendance")
			attendance.update(
				{
					"doctype": "Attendance",
					"employee": employee,
					"attendance_date": attendance_date,
					"status": attendance_status,
					"working_hours": working_hours,
					"shift": shift,
					"late_entry": late_entry,
					"early_exit": early_exit,
					"in_time": in_time,
					"out_time": out_time,
				}
			)

			# The arrival and departure fields must come from the punches. (A new Attendance is created with
			# every Time field set to the current clock time, which made both equal and the day "0 hours".)
			if in_time:
				attendance.custom_arrival_time = get_time(in_time).strftime("%H:%M:%S")
			if out_time:
				attendance.custom_departure_time = get_time(out_time).strftime("%H:%M:%S")

			# Lenient missing punch tagging
			if not out_time and in_time:
				attendance.custom_departure_time = "17:00:00"
				attendance.status = "Present"
				attendance.custom_review_status = "Must Check"
				attendance.custom_review_reason = "Missing checkout (Auto-completed 17:00:00)"
			elif not in_time and out_time:
				attendance.custom_arrival_time = "07:00:00"
				attendance.status = "Present"
				attendance.custom_review_status = "Must Check"
				attendance.custom_review_reason = "Missing checkin (Auto-completed 07:00:00)"
			else:
				if not getattr(attendance, "custom_review_status", None):
					attendance.custom_review_status = "Normal"

			if replacing and was_absent:
				note = WAS_ABSENT_NOTE
				if attendance.custom_review_status == "Must Check" and attendance.custom_review_reason:
					note = f"{note}. {attendance.custom_review_reason}"
				attendance.custom_review_status = "Must Check"
				attendance.custom_review_reason = note

			# Save as Draft (docstatus = 0) without submitting!
			attendance.flags.ignore_validate = False
			attendance.save()

			ec.update_attendance_in_checkins(log_names, attendance.name)
			return attendance

		except frappe.ValidationError as e:
			custom_handle_attendance_exception(log_names, str(e))
		except Exception as e:
			custom_handle_attendance_exception(log_names, str(e))

	else:
		frappe.throw(_("{} is an invalid Attendance Status.").format(attendance_status))


def custom_mark_attendance(
	employee,
	attendance_date,
	status,
	shift=None,
	leave_type=None,
	late_entry=False,
	early_exit=False,
):
	"""
	Replaces standard mark_attendance (used when marking Absent for dates with 0 checkins):
	1. Calls .save() instead of .submit() (docstatus = 0).
	2. Sets custom_arrival_time = "00:00:00" and custom_departure_time = "00:00:00".
	3. Flags custom_review_status = 'Must Check' with reason 'No checkins recorded'.
	"""
	savepoint = "attendance_creation"

	try:
		frappe.db.savepoint(savepoint)
		attendance = frappe.new_doc("Attendance")
		attendance.update(
			{
				"doctype": "Attendance",
				"employee": employee,
				"attendance_date": attendance_date,
				"status": status,
				"shift": shift,
				"leave_type": leave_type,
				"late_entry": late_entry,
				"early_exit": early_exit,
			}
		)

		if status == "Absent":
			attendance.custom_arrival_time = "00:00:00"
			attendance.custom_departure_time = "00:00:00"
			attendance.custom_review_status = "Must Check"
			attendance.custom_review_reason = "No checkins recorded"

		attendance.flags.ignore_validate = False
		attendance.save()
		if status == "Absent" and attendance.status != "Absent":
			# A weekend or holiday: the site records it as Present (0 hours) and punches only count as
			# overtime. Nothing is missing, so there is nothing for HR to review (or to block payroll).
			attendance.db_set({"custom_review_status": "Normal", "custom_review_reason": ""})
		return attendance.name

	except (att.DuplicateAttendanceError, att.OverlappingShiftAttendanceError):
		frappe.db.rollback(save_point=savepoint)
		return None
	except Exception:
		frappe.db.rollback(save_point=savepoint)
		return None


def custom_shift_mark_attendance(
	employee,
	attendance_date,
	status,
	shift=None,
	leave_type=None,
	late_entry=False,
	early_exit=False,
):
	"""
	The Shift Type job's own copy of mark_attendance, used for its Absent step. A day with a punch that has
	not been turned into attendance yet (a checkin still waiting for the job, a mobile punch waiting for
	review) is not marked Absent: the punch will become the attendance. Everything else is as custom_mark_attendance.
	"""
	if status == "Absent" and has_unprocessed_punches(employee, attendance_date):
		return None
	name = custom_mark_attendance(employee, attendance_date, status, shift, leave_type, late_entry, early_exit)
	if name and status == "Absent" and _has_marker():
		frappe.db.set_value("Attendance", name, "custom_auto_absent", 1, update_modified=False)
	return name


# (module, attribute, our replacement). The Shift Type job imported mark_attendance_and_link_log and
# mark_attendance into its own module before this app loaded, so replacing them only in the checkin and
# attendance modules left the hourly job calling HRMS's originals: submitted attendance, no review flags,
# and punches marked as skipped on a failure. Every place that holds a copy has to be patched.
PATCH_TARGETS = (
	(ec, "mark_attendance_and_link_log", "custom_mark_attendance_and_link_log"),
	(ec, "handle_attendance_exception", "custom_handle_attendance_exception"),
	(att, "mark_attendance", "custom_mark_attendance"),
	(st, "mark_attendance_and_link_log", "custom_mark_attendance_and_link_log"),
	(st, "mark_attendance", "custom_shift_mark_attendance"),
)


def apply_hrms_patches():
	"""
	Apply the in-memory replacements of HRMS functions (see PATCH_TARGETS).
	"""
	for module, name, ours in PATCH_TARGETS:
		setattr(module, name, globals()[ours])


def patches_active():
	"""(True, []) when every target is ours, otherwise (False, [what is still HRMS's own])."""
	missing = [
		f"{module.__name__}.{name}"
		for module, name, ours in PATCH_TARGETS
		if getattr(module, name, None) is not globals()[ours]
	]
	return (not missing), missing
