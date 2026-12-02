# Copyright (c) 2026, NDV and contributors
# For license information, please see license.txt

"""Settings, relying-party identity and the single-use challenge store. No ``webauthn`` import."""

import json
from urllib.parse import urlparse

import frappe

SETTINGS = "Mobile Punch Settings"
CHALLENGE_TTL_SECONDS = 120
CHALLENGE_PREFIX = "bio_mobile_punch_challenge:"

CONSENT_VERSION = "2026-11-v1"
# Draft wording: have counsel review it before the pilot.
CONSENT_TEXT = (
    "When you punch, this app reads your phone's location once and sends it to your employer's "
    "attendance system together with a signature made by your phone after you unlock it with your "
    "face, fingerprint or PIN. Your face and fingerprint never leave your phone and are not stored "
    "by the company. Location is never tracked in the background. Raw coordinates are deleted "
    "after the retention period set by HR; the punch time, site and result are kept as attendance "
    "records. You may ask HR to remove this phone at any time."
)

# Draft translations of the notice above. Have each one read by a native speaker and counsel before the pilot.
LANGUAGES = ("en", "ar", "hi", "ur")
CONSENT_TEXTS = {
    "en": CONSENT_TEXT,
    "ar": (
        "عند تسجيل الحضور، يقرأ هذا التطبيق موقع هاتفك مرة واحدة ويرسله إلى نظام الحضور لدى صاحب العمل مع توقيع "
        "يُنشئه هاتفك بعد أن تفتحه ببصمة الوجه أو بصمة الإصبع أو الرمز السري. لا تغادر بصمة وجهك أو إصبعك هاتفك "
        "ولا تحتفظ بها الشركة. لا يتم تتبع موقعك في الخلفية أبدًا. تُحذف الإحداثيات الدقيقة بعد مدة الاحتفاظ التي "
        "تحددها الموارد البشرية، بينما يُحتفظ بوقت التسجيل والموقع والنتيجة ضمن سجلات الحضور. يمكنك أن تطلب من "
        "الموارد البشرية إزالة هذا الهاتف في أي وقت."
    ),
    "hi": (
        "जब आप पंच करते हैं, तो यह ऐप आपके फ़ोन की लोकेशन एक बार पढ़ता है और उसे आपके नियोक्ता के उपस्थिति सिस्टम को "
        "भेजता है, साथ में एक हस्ताक्षर जो आपका फ़ोन तब बनाता है जब आप उसे चेहरे, फ़िंगरप्रिंट या पिन से अनलॉक करते हैं। "
        "आपका चेहरा और फ़िंगरप्रिंट आपके फ़ोन से बाहर कभी नहीं जाते और कंपनी उन्हें स्टोर नहीं करती। लोकेशन को बैकग्राउंड में "
        "कभी ट्रैक नहीं किया जाता। सटीक निर्देशांक HR द्वारा तय अवधि के बाद हटा दिए जाते हैं; पंच का समय, साइट और परिणाम "
        "उपस्थिति रिकॉर्ड के रूप में रखे जाते हैं। आप किसी भी समय HR से इस फ़ोन को हटाने के लिए कह सकते हैं।"
    ),
    "ur": (
        "جب آپ پنچ کرتے ہیں تو یہ ایپ آپ کے فون کی لوکیشن ایک بار پڑھتی ہے اور اسے آپ کے آجر کے حاضری سسٹم کو بھیجتی ہے، "
        "ساتھ ایک دستخط جو آپ کا فون اس وقت بناتا ہے جب آپ اسے چہرے، فنگر پرنٹ یا پن سے کھولتے ہیں۔ آپ کا چہرہ اور فنگر پرنٹ "
        "آپ کے فون سے باہر نہیں جاتے اور کمپنی انہیں محفوظ نہیں رکھتی۔ لوکیشن کو پس منظر میں کبھی ٹریک نہیں کیا جاتا۔ درست نقاط "
        "HR کی مقرر کردہ مدت کے بعد حذف کر دیے جاتے ہیں؛ پنچ کا وقت، سائٹ اور نتیجہ حاضری ریکارڈ کے طور پر رکھے جاتے ہیں۔ "
        "آپ کسی بھی وقت HR سے اس فون کو ہٹانے کا کہہ سکتے ہیں۔"
    ),
}


def current_language():
    lang = (getattr(frappe.local, "lang", None) or "en").lower()
    return lang if lang in LANGUAGES else "en"


def consent_text(lang=None):
    """
    The notice in the phone's language. A record in the desk's Translation list for the English text
    wins (that is how counsel's wording goes in without a deploy); otherwise the built-in draft.
    """
    lang = lang or current_language()
    if lang == "en":
        return CONSENT_TEXT
    translated = frappe._(CONSENT_TEXT) if getattr(frappe.local, "lang", None) == lang else CONSENT_TEXT
    if translated != CONSENT_TEXT:
        return translated
    return CONSENT_TEXTS.get(lang, CONSENT_TEXT)


def consent_version(lang=None):
    """The version stored with an acknowledgement; the language is part of it, because the wording differs."""
    lang = lang or current_language()
    return CONSENT_VERSION if lang == "en" else f"{CONSENT_VERSION}/{lang}"


GENERIC_FAILURE = "We could not verify this phone. Try again, or ask HR."


class MobilePunchError(Exception):
    """A refusal whose message is safe to show to the person using the phone."""


# Singles whose documented defaults are filled in after every migrate.
SINGLES_WITH_DEFAULTS = (SETTINGS, "Biometric Log Settings")


def get_single_setting(doctype, fieldname, default):
    """
    A Single's value, or ``default`` while it has never been stored. Frappe does not apply field defaults
    to a Single that has no stored row, and returns 0 for a missing number or tick.
    """
    found = frappe.db.sql("select value from `tabSingles` where doctype = %s and field = %s", (doctype, fieldname))
    row = found[0][0] if found else None
    if row is None or row == "":
        return default
    return type(default)(frappe.utils.cint(row)) if isinstance(default, (int, bool)) else row


def get_setting(fieldname, default):
    """A Mobile Punch Settings value, or ``default`` while it has never been stored."""
    return get_single_setting(SETTINGS, fieldname, default)


def fill_missing_defaults():
    """
    Store the documented default for every field of the settings Singles that has no saved value yet.
    A Single that existed before a field was added shows the new field empty in the desk (a tick-box shows
    unticked), and the next save would store that as a deliberate choice. Runs after every migrate and only
    touches fields with no stored value, so nothing HR has set is changed.
    """
    for doctype in SINGLES_WITH_DEFAULTS:
        if not frappe.db.exists("DocType", doctype):
            continue
        meta = frappe.get_meta(doctype)
        stored = {row[0] for row in frappe.db.sql("select field from `tabSingles` where doctype = %s", doctype)}
        for df in meta.fields:
            if df.default in (None, "") or df.fieldname in stored or df.fieldtype in frappe.model.no_value_fields:
                continue
            frappe.db.set_single_value(doctype, df.fieldname, df.default)


def is_enabled():
    return bool(get_setting("enabled", 0))


def get_origin():
    """Origin the browser must report, e.g. https://mrp.example.com (settings, else site URL)."""
    origin = (frappe.db.get_single_value(SETTINGS, "origin") or "").strip() or frappe.utils.get_url()
    return origin.rstrip("/")


def get_rp_id():
    return urlparse(get_origin()).hostname or ""


def store_challenge(challenge_b64, payload):
    cache = frappe.cache()
    cache.set(cache.make_key(CHALLENGE_PREFIX + challenge_b64), json.dumps(payload), ex=CHALLENGE_TTL_SECONDS)


def consume_challenge(challenge_b64):
    """Return the stored payload once; a second call, or an expired/unknown challenge, gives None."""
    cache = frappe.cache()
    key = cache.make_key(CHALLENGE_PREFIX + challenge_b64)
    value = cache.get(key)
    if not value or cache.delete(key) != 1:
        return None
    return json.loads(value)
