# Attendance from checkins

How punches (Employee Checkins from terminals, phones and manual punches) become Attendance.

## The chain

**Punch → Employee Checkin → HRMS's hourly job → draft Attendance with a review flag → HR reviews and submits**

HRMS runs `process_auto_attendance` every hour for each Shift Type with **Enable Auto Attendance** on. For
each employee and shift day it reads the punches (the Shift Type's rule; ours is "alternating IN and OUT"),
adds up the hours, creates the Attendance, links the punches to it so they are never processed again, and
then marks **Absent** for working days with no attendance.

## What the job needs

1. The Shift Type has **Enable Auto Attendance** on and **Process Attendance After** set (use the go-live
   date so history is untouched).
2. **Last Sync of Checkin** is set. HRMS only processes punches older than it and never sets it itself.
   With **Move Last Sync of Checkin to the Start of Each Day** on (Biometric Log Settings > Attendance from
   Checkins), an hourly step moves it to the start of today for every auto attendance Shift Type, so each
   finished day is built once with all its punches and today's unfinished day waits. It never moves it back.
3. **Every employee has a shift:** a Default Shift or a current Shift Assignment. Without one the employee's
   punches are skipped. With exactly one auto attendance Shift Type, a new employee gets it as Default Shift
   automatically (switch: **Give New Employees the Auto Attendance Shift**, on by default).

## What this app changes

- Attendance is created as an editable **draft** (not submitted) with a **review status**: Normal for a
  complete day, **Must Check** for a missing checkout (departure shown as 17:00) or missing checkin
  (arrival 07:00). A failure never marks the punches as skipped, so they can be reprocessed.
- Days with no punches become draft **Absent**, review status Must Check, reason "No checkins recorded".
- The arrival and departure fields come from the punches themselves.
- Payroll is blocked while a period still has **Must Check** attendance, so HR reviews before paying.
- Half Day and Absent hour thresholds on the Shift Type stay at **0** unless you choose a policy: at 0, any day
  with punches is Present.
- The custom Attendance rules still apply: working hours under 2 on a normal day is rejected (the punches
  stay unprocessed and the reason is in the Activity Log).

## What was wrong before (fixed 2026-12-02)

- The app replaced HRMS functions in the checkin module only. The Shift Type job holds its own copies, so it
  kept calling HRMS's originals (submitted attendance, no review flags).
- A new Attendance gets every Time field set to the current clock time, so arrival equalled departure and the
  day was rejected as "Work Hours equal 0".
- Punches without a shift crashed the job, and so did the Absent step.

## Daily check (Activity Log, area Attendance)

A daily job opens one Problem per condition, updates it each day and closes it when the cause is fixed:

- **Attendance customisations are not active:** the replacements did not load (HR is notified).
- **Active employees have no shift:** lists them (HR is notified).
- **Punches without a shift are not turned into attendance:** after giving the employee a shift, use
  **Fetch Shifts** on the Employee Checkin list.
- **Punches from finished days are still unprocessed:** older than 2 days with a shift but no attendance.

## Trial on a site

1. Pull and migrate. In Biometric Log Settings tick **Move Last Sync of Checkin to the Start of Each Day**.
2. On the Shift Type: Enable Auto Attendance on, **Process Attendance After** = the day you start.
3. Set **Default Shift** on the employees (bulk edit in the Employee list), then **Fetch Shifts** on the
   Employee Checkin list for punches already recorded.
4. After midnight the next hourly run builds yesterday's draft attendance. Review Must Check rows, then submit.
