# Face onboarding from a phone: plan

Status: plan only, nothing built (2026-12-01). Related: `MOBILE_PUNCH_PLAN.md` (phone punching and doors).

## 1. The idea

Today a face is enrolled by standing in front of a Hikvision terminal. The terminal keeps a small JPEG
of the face and builds its own recognition template from it. If the terminal accepts a *picture*, the
picture can come from anywhere, including the employee's phone, so we do not need to buy another
terminal (or tie up the test one) just to enrol people.

## 2. What the app already does (found in the code)

| Piece | Where | What it does |
| --- | --- | --- |
| Face field | Employee `custom_biometric_face_image` (private Attach Image) | Holds one JPEG per employee |
| Terminal to ERPNext | `fetch_face_from_device` | Reads the enrolled face off a terminal and stores it on the Employee |
| ERPNext to terminal | `upload_face_image_to_device` (ISAPI `Face/Record`, fallback `FDLib/FaceDataRecord`) | Pushes a JPEG to a terminal's face library |
| Replication | `sync_employee_to_devices`, `get_target_devices_for_employee` | Pushes the person **and the face image** to every terminal that employee is authorised on, using the door access rules |

So everything after "we have a good JPEG on the Employee" already exists, and an employee enrolled on
**any one** terminal can be copied to the others today. What is missing is only the **capture** step.

Two gaps in what exists: the upload sends the file **as is** (no resize, no format or quality check), so a
12-megapixel phone photo would very likely be refused by the terminal; and there is no review step.

## 3. Options

| Option | Cost | Quality of the face | Notes |
| --- | --- | --- | --- |
| A. Keep enrolling on a terminal, copy with the existing sync | A terminal is already there | Best: the same camera that recognises later | One enrolment station (even the test unit) is enough for the whole company |
| B. HR uploads good photos to the Employee (passport-style or taken with a phone), then Sync | None, no code | Good if the photo is frontal, even light, plain background | The cheapest first test; resizing helps |
| C. A phone page where the employee takes the photo (this plan) | Some build | Depends on the guidance and the checks | Removes HR from the loop; adds consent and approval needs |

These are stages, not rivals: B proves a phone or ID photo works on the terminal; C makes B self-service.

## 4. Phase 0: prove it with no code (half a day)

Before building, answer the one question that decides everything: **does a phone photo get recognised
at the reader as well as an on-terminal enrolment?**

1. On the test terminal, read what it accepts: the face-library capability call (image size, format,
   dimensions, file size) and the error returned for a bad picture. Needs the device password.
2. Take frontal photos of 3 to 5 staff on their phones, shrink each to the terminal's limits, attach them
   to the Employee, run **Sync to devices**.
3. Have each person stand at the reader in normal conditions, several times, near a window and indoors.
   Compare recognition against an on-terminal enrolment of the same person.
4. Note what the terminal rejects and why, to write the capture guidance.

Outcome: either "phone photos work, build C" or "they are not good enough, use A (or B with real photos)".

## 5. Phase 1: capture page, approval, push

- **Who can capture:** HR issues a single-use, expiring *face capture link* (the same pattern as phone
  enrolment, shorter life), or an employee with a passkey confirms a request for a new photo. Capture
  needs that proof, so nobody can upload a face for someone else.
- **Live camera only:** the page uses the front camera in the browser, with no gallery upload. It shows a
  guide oval, asks for a plain background, light on the face, eyes open, no hat or glasses, and a
  steady phone at arm's length. The page checks brightness and blur and asks for a retake when poor.
- **Server preparation:** turn the photo upright (phone EXIF), crop around the face area, scale to the
  limit found in Phase 0, save as JPEG under the size limit. Pillow is already in the Frappe stack.
- **New doctype "Face Enrolment":** employee, status (Requested, Captured, Approved, Pushed, Rejected),
  the photo (private), consent version and time, capture time, IP and browser, reviewer and note, and the
  last push result per terminal.
- **Approval by HR (on by default):** HR sees the photo beside the employee's record and approves or
  rejects. Approval copies it to `custom_biometric_face_image` and runs the existing sync. This is the
  main defence against someone enrolling a colleague's picture.
- **The terminal is the quality gate:** the push result (accepted or the reason it refused) is shown to
  HR and, for a refusal, the employee is asked to retake. No face-detection library needed at first.
- **Settings and alerts:** switch on or off, link lifetime, HR bell for each capture waiting approval,
  the same in-app style used elsewhere.

## 6. Phase 2: comfort and scale

- Employee self-service "update my face" with the passkey; yearly or on-request recapture.
- Per-terminal push status with a retry button, and automatic push when a new terminal is added.
- Bulk review screen for HR, translations of the capture page (ar, hi, ur) using the existing mechanism.
- Optional on-device face finding in the browser for better hints (a model download; weigh the size).

## 7. Data protection: the part that needs the most care

- **A face photo is biometric data** and sensitive under UAE PDPL. This is the opposite of the phone
  punching design, which deliberately stores no face. The existing passkey notice says faces are not
  stored by the company, and that remains true for *passkeys*; a face-onboarding notice must be separate
  and must not contradict it.
- **Separate consent** at capture, versioned and stored per photo (who, when, which text), drafted for
  counsel to review in each language.
- **Purpose and retention:** keep the ERPNext copy private and visible to HR roles only; delete it when the
  employee leaves (the terminal copy is removed by the existing sync); decide whether to keep it after
  pushing (needed for re-syncing a new terminal) or delete it and read it back from a terminal with
  `fetch_face_from_device` when needed.
- **Access and audit:** only HR Manager and System Manager; log approvals and pushes.
- **Existing exposure:** the app already stores faces pulled from terminals; the same consent and retention
  review applies to them.

## 8. Risks

- **Recognition quality** with phone photos: Phase 0 decides.
- **Terminal limits and models** differ; one model today, so test per model.
- **Fake enrolment** (a photo of a photo, or someone else's face): live camera only, passkey or link
  proof, HR approval, and the terminal's own liveness at recognition.
- **Phone camera quirks:** wide-angle front cameras distort faces held too close; iOS rotates by EXIF;
  Safari asks for camera permission each time. The guidance and processing cover these.
- **Fallback needed:** staff without a suitable phone, or whom the terminal will not accept, enrol at a
  terminal as now. Fingerprint, card and PIN are unaffected.

## 9. Recommendation

1. Do **Phase 0** first on the test terminal. It needs no new code and answers the real risk.
2. If phone photos work, build **Phase 1** (about 3 to 5 days with tests and the capture page), with
   approval on and consent reviewed by counsel before any real staff are asked.
3. Until then, option A already covers the "no extra device" goal: enrol each person once at the test
   terminal and let the sync copy them to every other terminal.

## 10. Open questions

- How many employees, and how many terminals, are in scope for onboarding?
- Is the test terminal the only unit that could act as the enrolment station?
- Who may approve a face (HR Manager only, or also a site supervisor)?
- Does counsel want the photo deleted from ERPNext after the terminals have it?
