# Mobile Punch (GPS + passkey) and Phone Door Access: Plan

Status: Phase 1 pushed (2026-11-28); Phases 2 and 3 built on the dev bench (2026-11-29). See sections 13 and 14. Not on production.

## 1. What we are building

Employees record attendance from their phone. The server checks **where** they are (GPS against a
site geofence) and **who** they are (a WebAuthn passkey, so the phone's own face/fingerprint check
proves it). A punch becomes a normal `Employee Checkin`, so shifts, attendance, payroll and the
existing Hikvision data keep working unchanged. Phase 3 lets the same proof open a door.

**No face image, face template or selfie is ever sent to or stored by us.** The phone OS does the
biometric check locally; our server only receives a cryptographic signature. This is the
data-protection design choice (see section 9).

## 2. Decisions already made

| Decision | Choice |
| --- | --- |
| Identity proof | Passkey (WebAuthn, user verification required), not selfie matching |
| Who has passkeys | Everyone via an **Employee Passkey** table, linked to the Employee, not to a User |
| Employees who also have a User (about 2) | Punch from inside their session; passkey enrolment is self-service from that session (no HR link). See 6.3 for the v14 constraint |
| Client | PWA first (`/punch`), native app only if needed later |
| Out of fence | Goes to a review queue (confirm, don't hard-block) |

## 3. Constraint found: Frappe version

`frappe-passkeys` needs Frappe >= 15.108. Production and the WSL dev bench are both **Frappe
14.101 / HRMS 14.38** (confirmed 2026-11-26), so that app cannot be installed and we cannot use its
`@passkey_protected` step-up or its credential tables. **Decision: section 6.3 option A.**

Plan: write a small WebAuthn module in this app using the `webauthn` (py_webauthn) library, and
reuse that app's tests (`soft_authenticator.py`, `fake_webauthn.py`) as a model.

**Phase 0 result (dry-run on the dev bench, nothing installed):** `webauthn==2.8.0`, the version
`frappe-passkeys` pins, would upgrade `cryptography` 44 to 50 and `pyOpenSSL` 25 to 26, but Frappe
v14 pins `cryptography~=44.0.1` and `pyOpenSSL~=25.0.0`, so **do not install 2.8.0**. Versions up to
`2.7.0` install without touching either (they add only `cbor2` and `asn1crypto`). Use
`webauthn==2.7.0` and add it to this app's dependencies; re-run the WebAuthn tests after install.
Note that `frappe-passkeys` notes some `webauthn` behaviours differ by version (sign-count handling,
`InvalidBackupFlags`, dropped `clientExtensionResults`), so our tests must pin those for 2.7.0.

Also: this HRMS copy has **no** latitude/longitude on `Employee Checkin`, so we add custom fields.

## 4. Data model (new doctypes in this app)

- **Attendance Site**: name, latitude, longitude, radius (m, default 150), max GPS accuracy (m,
  default 100), out-of-fence action (`Review` / `Reject`), optional link to Biometric Device(s) at
  that site, who may punch here (Allow all active employees, or an allowed-employee / department
  table), enabled.
- **Employee Passkey**: employee, credential_id (unique), public_key, sign_count, aaguid,
  transports, backup flags, device label (e.g. "Ali's iPhone"), enabled, created, last_used.
- **Passkey Enrolment Link**: employee, token **hash** (never the token), expires (24 h),
  used_on, issued_by. Single use.
- **Mobile Punch** (the audit record, one per attempt): employee, server_time, client_time,
  latitude, longitude, accuracy, site, distance_m, within_fence, passkey used, ip, user agent,
  flags (new device, clock skew, low accuracy, repeated identical coordinates, impossible travel),
  status (`Accepted` / `Pending Review` / `Rejected`), reviewed_by, review_note, linked
  Employee Checkin, `coordinates_purged` (see section 9).
- **Custom fields**: Employee Checkin `mobile_punch` (link), `latitude`, `longitude`; Employee
  `custom_mobile_punch_allowed` (check, default on) so individuals can be excluded.
- Checkins created from a phone use `device_id = "Mobile: <site>"` so existing reports separate them.

## 5. Server flows (whitelisted endpoints, `allow_guest` only where the passkey is the auth)

### 5.1 Enrolment
1. HR clicks **Issue Enrolment Link** on the Employee (HR Manager / System Manager only). The
   server creates a Passkey Enrolment Link and shows a QR/URL once; only the hash is stored.
2. Employee opens it on their phone: page shows the consent notice (section 9) and a button.
3. `enrol_start(token)` returns WebAuthn creation options. Settings: `userVerification: required`,
   `residentKey: required` (discoverable, so no username is typed), `attestation: none`, RP id =
   site host, user handle = random per employee (not the Employee ID).
4. `enrol_finish(token, credential)` verifies, stores the Employee Passkey, marks the link used,
   and records the consent acknowledgement. A second device needs a new link (HR approves
   additional phones).
5. Self-service for employees with a User: a logged-in **Add this phone** button skips the link.

### 5.2 Punch
1. `punch_options()` issues a challenge (stored in cache, single use, 120 s) and a request
   for a discoverable credential.
2. Phone asks for the GPS fix, then the passkey (Face ID / fingerprint). The browser signs the
   challenge.
3. `punch_submit(assertion, lat, lng, accuracy, client_time, requested_log_type)`:
   - verify the assertion (origin = site origin, RP id, challenge, sign count policy: a
     regression flags the passkey and goes to review rather than 500),
   - resolve the Employee from the passkey; refuse if not Active, exempt, or punch not allowed,
   - authoritative time = server time; flag if `abs(client - server) > 2 min`,
   - reject accuracy worse than the site limit with a clear message to retry,
   - pick the nearest allowed Attendance Site, Haversine distance, `within_fence`,
   - run the flag checks (new device, repeated identical coordinates to 5 decimals, travel faster
     than 150 km/h from the previous punch),
   - in fence and no blocking flags: create the Mobile Punch (`Accepted`) and the Employee Checkin
     through the existing `record_checkin` (so the cooldown debounce applies);
   - otherwise: `Pending Review`, **no checkin yet**; approval creates it with the original time.
4. Direction: **none**. The button just says Punch and `log_type` is left empty, exactly like the
   Hikvision punches; HRMS works out IN/OUT from the shift's "Alternating entries as IN and OUT"
   setting. Check that no shift used by phone punchers is set to "Strictly based on Log Type".
   HR fixes mistakes on the Employee Checkin.
5. Rate limits per IP and per passkey; every failure returns a generic message (no hint which
   check failed beyond "try again / ask HR").

### 5.3 Revocation
- Employee set to Left/Inactive/Suspended: all passkeys disabled (hook into the existing
  `employee_sync` events and the daily `revoke_departed_employees` job).
- HR can revoke one device from the Employee form; lost phone: revoke, issue a new link.

## 6. Clients

### 6.1 PWA at `/punch` (www page, no build step)
Screens: **Enrol** (consent + button), **Punch** (current site and distance, accuracy bar,
large IN/OUT button, last punch), **Result** (accepted / sent for review / try again). Manifest
and a service worker for the app shell only: **no offline punching**, because a punch needs a
fresh server challenge and server time.

Needs HTTPS: both geolocation and WebAuthn require a secure context. Passkeys are tied to the
site's domain (RP id), so a domain change makes them stale and everyone re-enrols.

### 6.2 Desk screens for HR
- **Mobile Punch** list with filters (status, site, flags), bulk approve/reject, and a map
  link per row; a **Pending Punch Review** report and a count on the HR workspace.
- Employee form: passkeys list, revoke, issue link.
- Attendance Site form with a map picker.

### 6.3 Employees with a User account
Two ways, decide at Phase 1:
- **A (recommended on v14):** they enrol through the in-session **Add this phone** button and punch
  with their Employee passkey like everyone else. One path, but it feels native because enrolment
  needs no HR link and the Punch button sits in their desk/portal.
- **B (needs v15+):** use `@passkey_protected` from `frappe-passkeys` for a fresh confirmation on
  each punch. Not possible while the site is on v14.

A punch through a session must still refuse if the User's linked Employee is not Active.

## 7. Phase 3: phone door access

- Add latitude/longitude/radius to Biometric Device (or link it to an Attendance Site).
- New `unlock_door_with_passkey(door, assertion, lat, lng, accuracy)`: Employee resolved from
  the passkey, authorised with the existing `is_employee_physically_authorized` and access
  shifts (today remote unlock only knows Users and Roles), must be inside the door's radius, then
  calls the existing `BiometricDevice.unlock_door`.
- Log to **Door Access Log** with method "Mobile Passkey" and the GPS fix.
- Off by default per door, never for high-security doors: a GPS fix inside a radius is weaker
  than standing at the reader, so this is for convenience gates and shutters.

## 8. Anti-spoofing: what we can and cannot do

A PWA cannot detect mock-location apps. We reduce the risk with accuracy limits, impossible-travel
and repeated-coordinate flags, new-device review, and the review queue. Residual risk: a determined
person can fake GPS, and someone who knows a colleague's phone PIN could punch for them (the OS may
accept the PIN when biometrics fail). A native app would add mock-location detection and device
attestation (Play Integrity / App Attest); only worth it for field staff if abuse appears.

## 9. Data protection

Not legal advice: confirm with counsel (UAE PDPL treats biometric data as sensitive).

- **No biometric data held by us.** Passkey public keys and counters are not biometric data.
- GPS only at the moment of a punch, never continuous; the consent notice is shown at enrolment
  and the acknowledgement is stored (who, when, which text version).
- Retention: after 90 days (configurable) a purge job blanks raw latitude/longitude and accuracy
  on Mobile Punch and Employee Checkin, keeping site, distance and `within_fence`.
- Access: Mobile Punch readable by HR Manager / System Manager only.
- Data minimisation: no selfie, no device fingerprinting beyond user agent and a device label.
- Separate item to review: the existing **face capture sync** stores enrolled face images in
  ERPNext. That is biometric data and already exists; check its consent and retention.

## 10. Phases

| Phase | Deliverable | Size |
| --- | --- | --- |
| 0 | Confirm production Frappe version; install and test `webauthn==2.8.0` on the dev bench; confirm HTTPS domain; decide 6.3 | S |
| 1 | Doctypes, custom fields, WebAuthn module, enrolment and punch endpoints, `/punch` PWA, review queue, revocation hooks | L |
| 2 | HR reports, retention purge job, flags tuning from real punches, pilot with a few employees | M |
| 3 | Phone door unlock (section 7) | M |
| 4 | Only if needed: native wrapper for mock-location detection, or upgrade to v15 and use `@passkey_protected` | L |

## 11. Testing

- Pure unit tests: Haversine and fence, flag rules, time-skew logic, token hashing and expiry.
- WebAuthn tests with a software authenticator (modelled on `frappe-passkeys` test helpers):
  good assertion, wrong challenge, replayed challenge, wrong origin/RP, sign-count regression,
  disabled credential, Left employee.
- Bench checks in the existing style (rolled back, commits refused): punch creates one checkin,
  debounce, out-of-fence goes to review and approval creates the checkin, revocation on Left.
- Manual on real phones (iOS Safari, Android Chrome): enrol, punch in/out, denied location
  permission, poor GPS, airplane mode, second device. Passkeys cannot be exercised in the
  built-in browser, so this part is by hand.

## 12. Open questions

1. ~~Is production Frappe v14 or newer?~~ Answered: v14, so 6.3 option A.
2. ~~Site coordinates and radii~~ Answered: Attendance Site is an ordinary record, so sites and their
   allowed employees can be added, edited or disabled at any time. Not fixed in advance; the pilot
   starts with the main site(s) and default radius 150 m.
3. ~~Out-of-fence default~~ Answered: `Review`.
4. ~~Direction~~ Answered: **auto only** (IN if the last checkin today is OUT or none, else OUT; no
   employee override). Section 5.2 step 4 changes accordingly: the button shows the direction but
   cannot change it; HR corrects mistakes on the Employee Checkin.
5. ~~Retention~~ Answered: raw GPS purged after 90 days. Mobile Punch records themselves are kept for
   audit (revisit with counsel).
6. ~~Consent~~ Answered: the **employee** acknowledges on the phone at enrolment; wording to be drafted
   for review by counsel; acknowledgement stored with date and text version.
7. ~~Phone door unlock~~ Answered: **deferred**. Phase 3 only after the attendance pilot.

## 13. Phase 1 as built (2026-11-26)

Code is in `biometric_integration/biometric_integration/mobile/` (`geo`, `engine`, `config`, `enrol`,
`punch`, `review`, `maintenance`, `api`), doctypes beside the existing ones, and the page at `www/punch.*`
with its assets in `public/punch/`. `webauthn==2.7.0` is a dependency in `pyproject.toml`.

Differences from the plan above:
- **Settings** live in a new single doctype **Mobile Punch Settings** (enable switch, site origin, duplicate
  window, GPS retention days, impossible-travel speed). The origin must be the real https address; passkeys
  are tied to it. Mobile Punch is **off** until `enabled` is ticked.
- **Blocking flags** (send an in-fence punch to review): `sign_count_regression` and `impossible_travel`.
  `new_device`, `clock_skew` and `repeated_coordinates` are recorded but do not block.
- **Accuracy:** worse than the site limit is saved as Rejected with a retry message.
- **Direction:** none; `log_type` is empty.
- **No service worker** yet (installable from the manifest only); punching needs the network anyway.
- **Rate limiting** is per IP only (300 a minute for punches, 30 per 10 minutes for enrolment); per-passkey
  limits are not built.
- **Purge** sets raw latitude, longitude and accuracy to 0 (the columns are not nullable) and marks the
  punch `coordinates_purged`.
- **Enrolment link** URL is shown once in a dialog from Employee, Biometric Access, Issue Phone Enrolment Link
  (no QR on purpose, so the token is not sent to a third party). Employees with a User use the same page
  and the **Add this phone to my account** link when signed in.
- **Review**: Mobile Punch list has Approve Selected / Reject Selected and a Pending Review filter button;
  the form has Approve / Reject. A dedicated report and a workspace count are not built yet.
- **Not built:** HR report, workspace count, per-site map picker (only an "open on map" link), second-device
  approval rules beyond HR issuing a new link.

Verified: 16 pure tests (geofence and flags, WebAuthn engine with a software authenticator), 26 rolled-back
site checks (enrolment, punch, review, revocation, purge, endpoint access) and the 23 existing checks all pass
on the dev bench; `/punch` renders and its calls work in the built-in browser. **Not verified:** a real phone
(iOS Safari, Android Chrome) with a real passkey and GPS, and anything on production.

Rollout when ready: push, `bench migrate` (new doctypes, custom fields), `pip install webauthn==2.7.0` (bench
does this from the app's dependencies), set Mobile Punch Settings origin to the https address, create one
Attendance Site, tick Enable, enrol one pilot employee.

## 14. Phases 2 and 3 as built (2026-11-29)

Built on the dev bench before the first real-phone test. 41 site checks, 16 pure tests and the 23
existing checks pass; the whole flow, including a door unlock that sent a real pulse to a fake Shelly
relay, was also run over HTTP against the dev server.

**Phase 2 (HR side)**
- Workspace "Biometric Integration": a **Phone Punching** group with a *Pending Punches* shortcut that
  shows the Pending Review count, plus Mobile Punches, Attendance Sites, the summary report and
  Mobile Punch Settings.
- Report **Mobile Punch Summary** (HR Manager, System Manager): per employee or per employee and day,
  with punches, accepted, pending, rejected, outside fence, flagged, first and last time.
- Map picker: instead of an embedded map, a **Use My Current Location** button on Attendance Site and on
  the door (stand at the place, press it) plus an Open on map link. No map library to maintain.
- Rate limit per passkey: 20 attempts a minute across punching and doors (on top of the per-IP limits).
- Not done: tuning the flag thresholds. That needs real punches from the pilot.

**Phase 3 (phone door unlock)**
- Off in two places: **Phone Door Unlock** in Mobile Punch Settings (master) and **Allow Unlock from
  Phone** on each Biometric Device. Both default off.
- Door fields on Biometric Device: name on phone, latitude, longitude, unlock radius (30 m) and worst
  GPS accuracy (30 m).
- `/punch` shows an **Open a door** button only when the master switch is on. One passkey check plus
  one GPS fix; the server opens the nearest enabled door within its radius, never more than one.
- Who may open: the door's existing rules (`is_employee_physically_authorized`: active, not exempt,
  open-to-all, individual rows or Biometric Access Role rows) plus the row's Biometric Access Shift
  must be running now. A row with no shift means any time. Employees need "phone punching allowed" too.
- Every result is final, nothing is queued: too far, too imprecise, wrong clock (over 2 minutes),
  sign-count regression, not on the list or outside the shift all refuse. A refusal that reached a door
  is written to the Door Access Log as Denied.
- Door Access Log gets method **Mobile Passkey**. Only the distance and accuracy are logged, never the
  coordinates, so the 90-day purge has nothing to blank there.
- A door challenge cannot be used for a punch and the other way round (each challenge carries its purpose).
- `BiometricDevice.unlock_door` was split: the relay pulse is now `_pulse_relay()` (no behaviour change
  for the desk unlock); the phone path calls it after its own checks.
- Residual risk is as in section 8, and larger for doors because the result is physical. Keep it for
  convenience gates and shutters; leave it off high-security doors.

## 15. Review alerts and a settings fix (2026-11-29)

- **Alerts:** a punch that lands in Pending Review sends an in-app notification (the bell) to every enabled
  HR Manager; when HR approves or rejects, an employee who has a login is told. Optional email to the
  employee (off by default). Email to HR follows each person's own Notification Settings. Messages carry
  the site and distance, never coordinates. A failure in alerts is logged and never stops a punch or review.
  Switches in Mobile Punch Settings: Tell HR, Tell Employee, Email Employee.
- **Bug found and fixed:** a Single that has never been saved has no stored row, so Frappe ignores field
  defaults and reads 0. That would have meant no 5-minute punch debounce, **GPS purge never running**, and
  alerts off on a fresh site. Every setting now reads through `config.get_setting(field, default)`.

## 16. More improvements (2026-11-29)

Built on the dev bench with the tests in `tests/mobile_checks.py` (60 site checks, 99 tests in all).

- **My recent punches** on `/punch`: the employee confirms with the passkey (its own single-use challenge,
  purpose "history") and sees their last 10 punches and 5 phone door unlocks with status and HR's note.
  No coordinates are returned.
- **Request a punch when GPS fails**: passkey plus a typed reason; saved as Pending Review with flag
  `no_gps`, no coordinates, no site. Approval creates the checkin as usual. Settings: allow on/off and
  most requests per employee per day (3). A request is never used as the "last known position".
- **Shared-phone check**: a different employee punching from the same connection, same browser and the
  very same coordinates (to about 0.1 m) within 15 minutes gets flag `shared_phone`, which sends the
  punch to review (blocking flag).
- **Lost phone and doors**: Employee > Biometric Access > **Revoke All Phones** (with a comment on the
  employee) and **Phone Door Unlocks** (Door Access Log filtered to the employee). A daily note to HR
  lists phone unlocks in the quiet hours (22:00 to 05:00 by default) or three or more refused tries.
- **Languages**: `/punch` and every phone-facing message in English, Arabic, Hindi and Urdu, right to left
  for Arabic and Urdu. The phone picks with `?lang=`; the choice is remembered. Text uses Frappe's own
  translation: `translations/{ar,hi,ur}.csv` in the app (read by `_()`), and a record in the desk's
  **Translation** list overrides any line, including the consent notice, with no deploy. The stored
  consent version carries the language (for example `2026-11-v1/ar`). A test fails if a phone-facing
  string has no translation in any language. **All translations are drafts for a native speaker and counsel.**
- **Rollout pack**: `PHONE_PUNCH_ROLLOUT.md` (HR set-up, employee messages in four languages, what each
  message means, pilot checklist).
- **Not built**: per-language HR-facing alerts (they stay English), translations of the desk forms
  (Frappe's own Employee and Attendance screens already follow each user's language).

## 17. Computers and spoofed locations (2026-11-29)

A VPN does not move the GPS fix (the fence never uses the IP address, and an IP-based position fails the
accuracy limit), but a laptop with its browser tools set to a fake position, or a phone passkey used on a
laptop, can fake location far more easily than a phone. So:

- **Flag `desktop_browser`** when the browser identifies itself as a computer. Mobile Punch Settings >
  **When the Browser Looks Like a Computer**: *Send to review* (default), *Allow* (flag recorded only) or
  *Refuse* (asks the employee to use their phone). **Phone door unlock is refused from a computer unless
  this is Allow.** A request without GPS from a computer is recorded with both flags.
- Detection (`geo.is_desktop_browser`): mobile or tablet tokens in the browser name, the browser's own
  mobile hint, and a Mac-looking browser with a touch screen (an iPad asking for the desktop site) count as
  a phone or tablet. Touch alone is not trusted, because touch-screen Windows laptops exist. An unknown
  browser is not guessed at.
- **Limit:** the browser can say it is a phone. This raises the bar; it does not close the gap. Only a
  native app (mock-location detection, Play Integrity / App Attest) does.
- Testing from your own laptop now goes to review. Set the option to Allow for the pilot if that is a problem.

## 18. Refused door attempts are logged (2026-11-29)

Phone unlock now finds the nearest phone-unlock door as soon as the passkey is verified. A refusal
that happens **inside that door's radius** is written to the Door Access Log as Denied (method
"Mobile Passkey") with the reason, the distance and the accuracy, never the coordinates:
GPS too imprecise, phone clock wrong, computer browser, passkey counter went backwards (also flags the
passkey), phone access not allowed for this employee, plus the earlier not-on-the-access-list and relay
failure. Not logged: attempts from outside the radius (no door to attach them to) and attempts that fail
before we know who it is (bad passkey, wrong challenge, rate limit). The daily note to HR no longer
counts the two technical reasons (GPS too imprecise, phone clock wrong) toward its "three or more
refused" rule, so someone struggling with weak GPS does not look like a probe.

## 19. Shorter enrolment links and an alert on enrolment (2026-11-29)

- The enrolment link now lives for **4 hours** by default (was a fixed 24), set in Mobile Punch Settings >
  *Enrolling Phones* > **Enrolment Link Valid for (hours)**, from 1 to 72; 0 or empty means 4. A link
  is a bearer key: whoever opens it first attaches their device to that employee. It works once, and a
  shorter life leaves less time for a forwarded link to be misused. A lapsed link is simply re-issued.
- Every enrolment now sends a bell notification to every enabled HR Manager: "Device enrolled: <employee>
  added '<device name>' using a link from HR / their own login". It never contains the link or any
  coordinates. Switch: **Tell HR When a Device Is Enrolled** (on by default).
- **Defaults after an upgrade:** a Single saved before a field existed shows the new field empty in the desk, and the next save would store that (a new tick-box saved unticked). After every migrate, `config.fill_missing_defaults` stores the documented default for each Mobile Punch Settings field that has no stored value, and never touches a value HR has set.
- **Most devices per employee:** Mobile Punch Settings > **Most Devices per Employee**, default 3 (1 to 10;
  0 means 3), counting enabled passkeys only. At the limit, enrolment says "You already have the most devices
  set up. Ask HR."; issuing a link in the desk is refused straight away ("<employee> already has N devices
  set up, the most allowed. Revoke one first."), and the limit is checked again when the passkey is stored,
  so two links used at the same moment cannot both fit. HR makes room by disabling or deleting a passkey.
- **Wording:** new text says "device", not "phone", because the same passkey flow could one day run on a
  tablet or a computer with reliable GPS. Older text still says phone.
