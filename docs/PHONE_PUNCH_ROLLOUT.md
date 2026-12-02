# Phone punching: rollout guide for HR

For the pilot (a handful of employees at one site). The design and limits are in `MOBILE_PUNCH_PLAN.md`.
The Arabic, Hindi and Urdu wording in this guide and in the app is a **draft**: have a native speaker and
counsel read it before it goes to staff.

## 1. One-time setup (about 20 minutes)

1. **Server**: pull the app, `pip install "webauthn==2.7.0"`, `bench migrate`, `bench build`, `bench restart`.
2. **Mobile Punch Settings**
   - **Origin**: the exact https address employees will use, for example `https://test.sciencelabinc.com`.
     Passkeys belong to this address. If it changes, everyone has to set up their phone again.
   - **Enable**: tick it last.
   - Leave **Phone Door Unlock** off for the pilot.
3. **Attendance Site**: add the workplace. Stand there and press **Use My Current Location**, or paste
   coordinates. Start with a radius of 150 m and "Send to review" for outside punches.
4. **Check the notice**: open `/punch?lang=en` (and `ar`, `hi`, `ur`) and read the consent text. To change
   a translation without a developer, add a record in the desk under **Translation** (language, the English
   text as source, your wording as translation). It takes effect straight away.
5. **Pick the pilot group**: 3 to 5 employees at one site, with a mix of Android and iPhone.

## 2. Set up each employee (2 minutes each)

1. Open the Employee, **Biometric Access > Issue Phone Enrolment Link**. Copy the link (it is shown once).
2. Send it **only to that employee**, on their own phone. It works once and expires after the time set in Mobile Punch Settings (default 4 hours).
3. They open it, read the notice, tick the box, tap **Create passkey** and confirm with their face,
   fingerprint or PIN. Suggest they add the page to their home screen.
4. Employees who already have a login can instead open `/punch` while signed in and tap **Add this phone
   to my account**.

### Message to send (copy and paste)

**English**
> Hello. Please use this link on your own phone to set up phone punching: {link}
> Read the short notice, tick the box, tap "Create passkey" and confirm with your face, fingerprint or PIN.
> The link works once and expires in 4 hours. After that, open {site}/punch each time you arrive and tap Punch.
> Allow location when asked. Do not share this link.

**العربية** (مسودة)
> مرحبًا. يرجى استخدام هذا الرابط على هاتفك الشخصي لإعداد تسجيل الحضور بالهاتف: {link}
> اقرأ الإشعار القصير، وضع علامة في المربع، ثم اضغط «إنشاء مفتاح مرور» وأكّد ببصمة الوجه أو الإصبع أو الرمز السري.
> الرابط يعمل مرة واحدة وتنتهي صلاحيته خلال 4 ساعات. بعد ذلك افتح {site}/punch?lang=ar عند وصولك واضغط «تسجيل الحضور».
> اسمح بالوصول إلى الموقع عند الطلب. لا تشارك هذا الرابط.

**हिन्दी** (मसौदा)
> नमस्ते। फ़ोन से पंच सेट करने के लिए कृपया यह लिंक अपने ही फ़ोन पर खोलें: {link}
> छोटा नोटिस पढ़ें, बॉक्स पर टिक करें, "पासकी बनाएँ" दबाएँ और चेहरे, फ़िंगरप्रिंट या पिन से पुष्टि करें।
> लिंक केवल एक बार काम करता है और 4 घंटे में समाप्त हो जाता है। उसके बाद हर बार पहुँचने पर {site}/punch?lang=hi खोलें और "पंच करें" दबाएँ।
> पूछे जाने पर लोकेशन की अनुमति दें। यह लिंक किसी से साझा न करें।

**اردو** (مسودہ)
> السلام علیکم۔ فون سے پنچ سیٹ اپ کرنے کے لیے براہِ کرم یہ لنک اپنے ہی فون پر کھولیں: {link}
> مختصر نوٹس پڑھیں، خانے میں نشان لگائیں، "پاس کی بنائیں" دبائیں اور چہرے، فنگر پرنٹ یا پن سے تصدیق کریں۔
> لنک صرف ایک بار کام کرتا ہے اور 4 گھنٹوں میں ختم ہو جاتا ہے۔ اس کے بعد ہر بار پہنچنے پر {site}/punch?lang=ur کھولیں اور "پنچ کریں" دبائیں۔
> پوچھنے پر لوکیشن کی اجازت دیں۔ یہ لنک کسی کو نہ دیں۔

## 3. What employees see

| Message | Meaning | What to do |
| --- | --- | --- |
| Welcome / Punch recorded | Accepted. An Employee Checkin was created. | Nothing. |
| Sent for review | Outside the allowed area, or something looked odd. | HR decides (section 4). |
| Not recorded: too imprecise | GPS was not accurate enough. | Move to an open spot and try again. |
| Location is blocked | They refused location. | Phone settings, allow location for the site. |
| Location not working? Send a request | The phone tried but could not get a good fix (basement, store, weak signal). Not offered when the employee has simply blocked location: they must allow it. | They give a reason and confirm with their passkey; HR decides. |
| We could not verify this phone | Passkey missing, disabled or used twice. | Ask HR to check the phone's passkey. |

They can tap **My recent punches** to see what happened to each punch. Tell them to report any punch
they did not make.

## 4. HR day to day

- The workspace **Biometric Integration > Phone Punching** shows **Pending Punches** with a count. HR
  Managers also get a bell notification for each one.
- Open the Mobile Punch, check the map link and the employee's reason, then **Approve** (creates the
  Employee Checkin at the original time) or **Reject**. Add a note; the employee is told.
- **Mobile Punch Summary** report: one row per employee or per employee and day, with flags.
- Punches from a laptop or desktop browser are held for review (flag `desktop_browser`); change this in Mobile Punch Settings under *When the Browser Looks Like a Computer*. Phone doors refuse computers.
- Flags worth a look: `shared_phone` (one phone used for two people), `impossible_travel`,
  `sign_count_regression` (a cloned passkey), `new_device`, `no_gps`.
- Each employee can have up to **3 devices** by default (Mobile Punch Settings > Most Devices per Employee). At the limit, revoke one in the Phone Passkeys list before issuing a new link.
- **Lost or stolen phone**: Employee > Biometric Access > **Revoke All Phones**, then issue a new link.
  Employees who leave or become Inactive lose their phones automatically.
- To see where a punch came from, use the **Punch Source** column on Employee Checkin (Biometric Device, Mobile, Manual, Other), or open the linked Mobile Punch for its GPS result and flags.
- **Something wrong?** Open the Biometric Integration workspace: **Open Problems** shows what failed and has not been dealt with, and the Activity Log shows security events and who changed which setting (see `ACTIVITY_LOG.md`).
- Each night, punch coordinates older than the retention period (90 days) are blanked.

## 5. Pilot checklist (one week)

- [ ] Each pilot employee has enrolled and punched at least once on their own phone.
- [ ] One punch from outside the fence went to review and was approved.
- [ ] One "GPS not working" request was sent and decided.
- [ ] The second phone of one employee was added and the first revoked.
- [ ] HR read the Mobile Punch Summary and the flags with no surprises.
- [ ] Employees were asked: was it quick enough, any wrong "outside the area" results (adjust the radius).
- [ ] The consent wording in every language was read by a native speaker and counsel.

## 6. Doors (later, only after the attendance pilot)

Tick **Phone Door Unlock** in Mobile Punch Settings, then **Allow Unlock from Phone** on one convenience
gate, stand at it and press **Use My Current Location** in the Phone Unlock section. Keep the radius at
30 m. Do not enable high-security doors. The daily note to HR reports unlocks in the quiet hours (22:00 to
05:00 by default).
