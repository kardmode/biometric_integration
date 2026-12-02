# Copyright (c) 2026, NDV and contributors
# For license information, please see license.txt

from datetime import datetime
import frappe
from biometric_integration.biometric_integration import activity
from frappe import _
from frappe.utils import get_datetime, get_time, getdate

import hrms.hr.doctype.attendance.attendance as att
import hrms.hr.doctype.employee_checkin.employee_checkin as ec
import hrms.hr.doctype.shift_type.shift_type as st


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
		try:
			frappe.db.savepoint("attendance_creation")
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
		return attendance.name

	except (att.DuplicateAttendanceError, att.OverlappingShiftAttendanceError):
		frappe.db.rollback(save_point=savepoint)
		return None
	except Exception:
		frappe.db.rollback(save_point=savepoint)
		return None


# (module, attribute, our replacement). The Shift Type job imported mark_attendance_and_link_log and
# mark_attendance into its own module before this app loaded, so replacing them only in the checkin and
# attendance modules left the hourly job calling HRMS's originals: submitted attendance, no review flags,
# and punches marked as skipped on a failure. Every place that holds a copy has to be patched.
PATCH_TARGETS = (
	(ec, "mark_attendance_and_link_log", "custom_mark_attendance_and_link_log"),
	(ec, "handle_attendance_exception", "custom_handle_attendance_exception"),
	(att, "mark_attendance", "custom_mark_attendance"),
	(st, "mark_attendance_and_link_log", "custom_mark_attendance_and_link_log"),
	(st, "mark_attendance", "custom_mark_attendance"),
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
