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


GENERIC_FAILURE = "We could not verify this phone. Try again, or ask HR."


class MobilePunchError(Exception):
    """A refusal whose message is safe to show to the person using the phone."""


def get_setting(fieldname, default):
    """
    A Mobile Punch Settings value, or ``default`` while the page has never been saved. Frappe does not
    apply field defaults to a Single that has no stored row, and returns 0 for a missing number or tick.
    """
    found = frappe.db.sql("select value from `tabSingles` where doctype = %s and field = %s", (SETTINGS, fieldname))
    row = found[0][0] if found else None
    if row is None or row == "":
        return default
    return type(default)(frappe.utils.cint(row)) if isinstance(default, (int, bool)) else row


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
