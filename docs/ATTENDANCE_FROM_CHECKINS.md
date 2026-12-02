# Attendance from checkins

How punches (Employee Checkins from terminals and phones) become Attendance.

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
- Days with no punches become draft **Absent**, review status Must Check, reason "No checkins recorded". A day
  that has a punch not yet turned into attendance (a checkin waiting for the job, a phone punch waiting for
  review) is **not** marked Absent: the punch will become the attendance.
- **Punches that arrive after an automatic Absent replace it.** The draft Absent the job made is deleted and
  the day becomes Present from the punches, review status Must Check, reason "Was Absent (no checkins);
  updated from punches". An Absent that HR or an import entered, or HR verified, is never replaced. The job
  marks its empty records with a read-only tick, **Made by Automatic Attendance (No Punches)**, and only a marked
  record whose times are still 00:00 and that is not Verified can be replaced. (Records made before the tick
  existed are recognised by HRMS's "marked Absent" comment, which only works on an English site.)
- **Existing attendance wins** (see the table below). Late punches are attached to it and it is not changed.
- A person who turns an attendance into Present, or changes its arrival or departure, in the desk must write a
  new **Review Reason** (for example "Forgot to punch, confirmed by manager"). Imports and the automatic jobs
  are not asked.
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

## Rules of thumb (read this first)

**For the job to run at all, all three on the Shift Type:**
1. **Enable Auto Attendance** is ticked.
2. **Process Attendance After** is your go-live date (a fixed date you choose, once).
3. **Last Sync of Checkin** is current (the app moves it to the start of each day, if the switch is on).

**Shift Type settings that match how UNIS works:** Determine Check-in and Check-out = *Alternating entries as
IN and OUT*; Working Hours Calculation Based On = *First Check-in and Last Check-out*. The first punch of the
shift day is the arrival and the last is the departure, whatever is in between and whatever log type the
punches have (ours have none). Half Day and Absent thresholds stay 0 unless you choose a policy.

| Case | What happens |
| --- | --- |
| Employee has **no shift** (no Default Shift, no Shift Assignment) | Nothing automatic: no attendance and no absence. The daily check lists them. |
| Employee **has the shift**, punches on a day | Draft attendance from the first and last punch. Complete day = Normal; one punch = Must Check. |
| Employee **has the shift**, no punches on a working day | Draft **Absent**, review status **Must Check** ("No checkins recorded"). Needs no checkins at all. |
| Day **already has attendance** (imported from UNIS, entered by hand, made early for payroll) | It **wins**, whether or not the employee has a shift: it is never changed. The punches are attached to it (so they are not retried every hour) and, only when arrival or departure differ by more than the tolerance (Biometric Log Settings, 30 minutes), one Info entry in the Biometric Activity Log lists both. HR can correct the attendance after payroll if they want to. |
| **Weekend** (the weekend days in MRP Regulations) | With no punches: Present with 0 hours, review Normal, nothing for HR to check (same as the UNIS import). Punches on that day only count as overtime, and replace the empty record if they arrive afterwards. |
| Day has a draft **Absent the job made**, then punches arrive | The Absent is replaced by Present from the punches, Must Check, reason "Was Absent (no checkins); updated from punches". |
| Day has a punch that is **not processed yet** | The Absent step leaves the day alone until it is. |
| Employee forgot to punch | HR edits that day's Attendance (arrival, departure, and a new Review Reason). There is no manual punch any more: it was ignored once the day had attendance, and it had no reason. |
| Employee has the shift, but the **punches have no shift** (they were recorded before the employee had one) | The job skips the punches, but the absent step does not know about them, so the day can still be drafted Absent. Run **Fetch Shifts** before the first run; otherwise delete the draft Absent for that day, then the next run uses the punches. |
| Today's unfinished day | Always left until tomorrow. |

A shift is stamped on a punch **when the punch is created**, from the employee's shift at that moment.

## Which punches become checkins

| Source | Checkin |
| --- | --- |
| Terminal (push events, daily pull) | Yes, source Biometric Device, at the punch time. |
| Phone punch, accepted | Yes, source Mobile, at the punch time. |
| Phone punch **held for review** | **No checkin until HR approves.** Then it is created at the original time. |
| Phone punch rejected | Never. |

All behave the same afterwards: each gets the employee's shift when created and counts as a normal punch in the
first/last rule. A punch that arrives after a day already has attendance is attached to that attendance and never changes it:
edit the attendance instead.

## Trial on a site

1. Pull and migrate. In Biometric Log Settings tick **Move Last Sync of Checkin to the Start of Each Day**.
2. On the Shift Type: Enable Auto Attendance on, **Process Attendance After** = the day you start.
3. Set **Default Shift** on the employees (bulk edit in the Employee list), then **Fetch Shifts** on the
   Employee Checkin list for punches already recorded.
4. After midnight the next hourly run builds yesterday's draft attendance. Review Must Check rows, then submit.
