# Biometric Activity Log

One place for what went wrong, what matters for security, and who changed what. It replaces the Error
Log for everything this app catches on purpose, because the Error Log is shared by every app on the site
and ours got lost in it. Open it from the Biometric Integration workspace: **Open Problems** (with a
count), **Biometric Activity Log**, **Log Settings** (not Frappe's own Activity Log, which records logins).

## What goes in it

| Kind | Meaning | Examples |
| --- | --- | --- |
| **Problem** | Something failed that we caught | A terminal event could not be processed, a checkin could not be created, a revoke did not reach a terminal, an alert could not be sent, a phone door relay did not answer, an import row failed |
| **Security** | Something that matters for access | A door alarm (forced open, duress, tamper, held open, blacklist), a refused door attempt by a known person or a phone, a passkey whose counter went backwards, a punch held for a suspicious flag, a device enrolled, an enrolment link issued, all devices revoked, devices disabled because the employee left |
| **Admin** | A person changed something | A door's settings or who may open it, a site's position or radius, any Mobile Punch Settings or Log Settings value, a device passkey disabled or deleted, a punch approved or rejected, Last Sync of Checkin moved |
| **Info** | Worth a look, not a failure | Punches that differ from the attendance already recorded (arrival or departure off by more than the tolerance); what the nightly clean-up removed |

Each entry has an area (Events, Doors, Sync, Phone Punching, Alerts, Import, Attendance, Settings),
a severity (Info, Warning, Error), the employee and device when there is one, who did it, and a link to
the record behind it (Mobile Punch, Door Access Log, Employee Passkey, the device, and so on).

## What does not go in it

Routine successes stay only in their own records: every punch (Employee Checkin, Mobile Punch), every
normal door grant (Door Access Log), every terminal event (Biometric Event Log). A terminal refusing an
unknown face is not logged here either, since that would bury the rest. Attempts that fail before we know
who it is (a bad passkey) and far-away door attempts are not logged, as before.

## Settings (Biometric Log Settings)

- **Keep Activity Log Entries (days):** 365 by default. Older entries are deleted each night. `0` keeps
  everything. **Unresolved Problems are never deleted**, so nothing nobody has dealt with disappears.
- **Report Punch Differences Over (minutes):** 30 by default (Attendance from Checkins). When punches arrive for a day
  that already has attendance (imported or made early for payroll), the attendance stays, and one Info entry lists
  both if arrival or departure differ by more than this. 0 reports every difference.
- **Tell HR About Sync Problems:** on by default. A Problem in the Sync area (a change that could not be sent
  to, or removed from, a terminal, for example a leaver who may still have access) sends every enabled HR
  Manager a bell notification.

## Keeping other records (Biometric Log Settings > Keeping Other Records)

Every number is in days, and **0 keeps everything**, so nothing is deleted until you choose. A nightly job
applies them and, when it removes anything, leaves one Info entry in the Activity Log saying what.

| Setting | Default | What it clears |
| --- | --- | --- |
| Keep Finished Terminal Events | 90 | Biometric Event Log rows that were processed, duplicate or skipped. Rows in Error are always kept for review. (This was fixed at 90 in the code before.) |
| Keep Door Access Log Entries | 0 (keep) | Door Access Log rows. A year (365) is a common choice. |
| Keep Mobile Punch Records | 0 (keep) | Accepted and Rejected punches only. Punches waiting for review are never deleted. The checkin a punch created is kept; it only loses its link back. GPS coordinates are blanked separately (Mobile Punch Settings). |
| Delete Disabled Device Passkeys After | 0 (keep) | Passkeys that are disabled, counted from when they were last changed. Removes the stored public key and consent record for a device that can no longer be used. Enabled passkeys are never touched. |
| Delete Used or Expired Enrolment Links After | 0 (keep) | Link rows that were used or expired. They hold only a hash of the link. |

Suggested for a live system: events 90, door log 365, mobile punches 365, disabled passkeys 90,
enrolment links 90. The Activity Log has its own setting above (365).

## Punch Source on Employee Checkin

A read-only **Punch Source** field says how each checkin was recorded, with a list column and a filter:

| Source | From |
| --- | --- |
| Biometric Device | A terminal (pushed events and the daily pull) |
| Mobile | A phone passkey punch |
| Manual | An older record made by the retired Manual Punch screen (no new ones are created) |
| Other | Anything else: a checkin made by hand in HRMS, or an old one from a device that no longer exists |

It is filled in when the checkin is created. Checkins that existed before the field are labelled once after
the next migrate, from their device ID (and the Mobile Punch link), and nothing already set is changed.
The UNIS importer creates **Attendance** directly and no checkins, so it has no source here.

## Working with it

- Filter by kind, severity, area, employee or device. Problems show red, amber or blue by severity.
- **Open Problems** button and the workspace count show unresolved Problems. Select rows and use
  **Actions > Mark Resolved** (HR Manager and System Manager).
- Entries cannot be edited or created by hand; only the Resolved tick can be changed.
- Deleting an employee or device is never blocked by log entries that mention them.

## For developers

- Use `activity.problem(area, title, error=None, employee=..., device=...)`, `activity.security(...)` and
  `activity.admin(...)` from `biometric_integration/activity.py`. They never raise. If our own log cannot be
  written, they fall back to the Error Log as a last resort, and that is the only place `frappe.log_error`
  is still called. A test fails if it appears anywhere else.
- If a linked employee or device no longer exists, the entry is still saved with a note that links were dropped.
- Changes to the watched doctypes (Biometric Device, Attendance Site, Mobile Punch Settings, Biometric Log
  Settings, Employee Passkey) are recorded by `activity.track_update` and `track_delete` doc events. Fields
  are listed explicitly (a device's password is never read); child tables such as the allowed-employee list
  are compared too. To watch another doctype, add it to `WATCHED` and register the two hooks.
- The doc events skip install, migrate and patch runs so nothing is logged for the system's own setup.
