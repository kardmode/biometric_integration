# Copyright (c) 2026, NDV and contributors
# For license information, please see license.txt

"""
Mobile punch checks that need a real site (rolled back, commits refused):

    cd ~/frappe-bench/sites
    ../env/bin/python -m biometric_integration.biometric_integration.tests.mobile_checks mrp.localhost [-v] [-k name]

Needs redis (challenges live in the cache) and ``webauthn==2.7.0``.
"""

import argparse
import json
import os
import sys
import unittest

import frappe
from frappe.utils import add_to_date, now_datetime

from biometric_integration.biometric_integration.mobile import api, config, enrol, maintenance, punch, review
from biometric_integration.biometric_integration.tests.bench_checks import BenchCase, _refuse_commit
from biometric_integration.biometric_integration.tests.soft_authenticator import SoftAuthenticator, b64url_decode

ORIGIN = "https://punch.test"
RP = "punch.test"
LAT, LNG = 25.2048, 55.2708
FAR = (25.3048, 55.2708)  # about 11 km north


class MobileCase(BenchCase):
    def setUp(self):
        super().setUp()
        self.addCleanup(frappe.db.rollback)  # tearDown does not run when setUp fails
        frappe.local.request_ip = "127.0.0.1"
        frappe.db.set_single_value(config.SETTINGS, "enabled", 1)
        frappe.db.set_single_value(config.SETTINGS, "origin", ORIGIN)
        frappe.db.set_single_value(config.SETTINGS, "cooldown_minutes", 5)
        frappe.db.set_single_value(config.SETTINGS, "gps_retention_days", 90)
        frappe.db.set_single_value(config.SETTINGS, "max_speed_kmh", 150)
        self.emp = self.emps[0].name
        frappe.db.set_value("Employee", self.emp, "custom_mobile_punch_allowed", 1)
        for site in frappe.get_all("Attendance Site", pluck="name"):
            frappe.db.set_value("Attendance Site", site, "enabled", 0)  # only our site counts
        self.site = frappe.get_doc(
            {
                "doctype": "Attendance Site",
                "site_name": "ZZ Test Site",
                "latitude": LAT,
                "longitude": LNG,
                "radius_m": 150,
                "max_accuracy_m": 100,
                "out_of_fence_action": "Review",
            }
        ).insert(ignore_permissions=True)
        self.auth = SoftAuthenticator(seed=self.id())
        self.counter = 0
        self.enrol_phone(self.emp, self.auth)

    def enrol_phone(self, employee, auth, label="Test phone"):
        link = enrol.issue_link(employee)
        token = link["url"].split("enrol=")[1]
        row = enrol.get_valid_link(token)
        started = enrol.start(employee, enrol.PURPOSE_LINK, row.name)
        credential = auth.registration(
            challenge_b64=started["options"]["challenge"], rp_id=RP, origin=ORIGIN
        )
        name = enrol.finish(
            credential, enrol.PURPOSE_LINK, employee=employee, link_name=row.name, device_label=label, consent=True
        )
        # a real authenticator hands back the user handle it was given at registration
        auth.user_handle = b64url_decode(started["options"]["user"]["id"])
        return token, name

    def assertion(self, **overrides):
        options = punch.issue_options()
        self.counter += 1
        args = {"challenge_b64": options["challenge"], "rp_id": RP, "origin": ORIGIN, "sign_count": self.counter}
        args.update(overrides)
        return self.auth.assertion(**args)

    def do_punch(self, lat=LAT, lng=LNG, accuracy=10, **assertion_overrides):
        return punch.submit(self.assertion(**assertion_overrides), lat, lng, accuracy)

    def refused(self, *args, **kwargs):
        with self.assertRaises(config.MobilePunchError):
            self.do_punch(*args, **kwargs)

    def checkins(self):
        return frappe.get_all("Employee Checkin", filters={"employee": self.emp}, fields=["name", "time", "device_id", "log_type", "custom_mobile_punch", "custom_latitude"])


class TestEnrolment(MobileCase):
    def test_enrolment_stores_a_passkey_with_consent(self):
        row = frappe.get_all("Employee Passkey", filters={"employee": self.emp}, fields=["*"])[0]
        self.assertEqual(row.enabled, 1)
        self.assertEqual(row.consent_version, config.CONSENT_VERSION)
        self.assertTrue(row.consent_acknowledged_on)
        self.assertEqual(row.device_label, "Test phone")

    def test_link_is_single_use_hashed_and_expires(self):
        token, _name = self.enrol_phone(self.emps[1].name, SoftAuthenticator(seed="second"))
        with self.assertRaises(config.MobilePunchError):
            enrol.get_valid_link(token)  # used
        stored = frappe.db.get_value("Passkey Enrolment Link", {"employee": self.emps[1].name}, "token_hash")
        self.assertNotEqual(stored, token)
        self.assertEqual(stored, enrol.hash_token(token))
        link = enrol.issue_link(self.emps[2].name)
        tok = link["url"].split("enrol=")[1]
        frappe.db.set_value("Passkey Enrolment Link", {"token_hash": enrol.hash_token(tok)}, "expires_on", add_to_date(now_datetime(), hours=-1))
        with self.assertRaises(config.MobilePunchError):
            enrol.get_valid_link(tok)
        with self.assertRaises(config.MobilePunchError):
            enrol.get_valid_link("not-a-token")

    def test_needs_consent_and_active_employee_and_fresh_challenge(self):
        link = enrol.issue_link(self.emps[1].name)
        row = enrol.get_valid_link(link["url"].split("enrol=")[1])
        started = enrol.start(self.emps[1].name, enrol.PURPOSE_LINK, row.name)
        cred = SoftAuthenticator(seed="c1").registration(challenge_b64=started["options"]["challenge"], rp_id=RP, origin=ORIGIN)
        with self.assertRaises(config.MobilePunchError):
            enrol.finish(cred, enrol.PURPOSE_LINK, employee=self.emps[1].name, link_name=row.name, consent=False)
        # the challenge survived the consent refusal only because it was not consumed first
        with self.assertRaises(config.MobilePunchError):
            enrol.finish(cred, enrol.PURPOSE_SELF, employee=self.emps[1].name, link_name=None, consent=True)
        frappe.db.set_value("Employee", self.emps[2].name, "status", "Left")
        with self.assertRaises(frappe.ValidationError):
            enrol.issue_link(self.emps[2].name)

    def test_second_phone_and_duplicate_credential(self):
        self.enrol_phone(self.emp, SoftAuthenticator(seed="phone2"), label="Second")
        self.assertEqual(frappe.db.count("Employee Passkey", {"employee": self.emp}), 2)
        handles = set(frappe.get_all("Employee Passkey", filters={"employee": self.emp}, pluck="user_handle"))
        self.assertEqual(len(handles), 1, "one user handle per employee")
        with self.assertRaises(config.MobilePunchError):
            self.enrol_phone(self.emp, self.auth)  # same credential again

    def test_self_service_links_to_the_session_user(self):
        user = frappe.db.get_value("Employee", self.emp, "user_id")
        if not user:
            user = "zz-mobile-test@example.com"
            if not frappe.db.exists("User", user):
                frappe.get_doc({"doctype": "User", "email": user, "first_name": "ZZ", "send_welcome_email": 0}).insert(ignore_permissions=True)
            frappe.db.set_value("Employee", self.emp, "user_id", user, update_modified=False)
        self.assertEqual(enrol.employee_for_session_user(user), self.emp)
        self.assertIsNone(enrol.employee_for_session_user("Guest"))
        frappe.set_user(user)
        try:
            started = enrol.start(self.emp, enrol.PURPOSE_SELF)
            cred = SoftAuthenticator(seed="self").registration(challenge_b64=started["options"]["challenge"], rp_id=RP, origin=ORIGIN)
            enrol.finish(cred, enrol.PURPOSE_SELF, employee=self.emp, consent=True)
        finally:
            frappe.set_user("Administrator")
        self.assertEqual(frappe.db.count("Employee Passkey", {"employee": self.emp}), 2)


class TestPunch(MobileCase):
    def test_inside_the_fence_creates_one_checkin_without_direction(self):
        res = self.do_punch()
        self.assertEqual(res["status"], "Accepted")
        self.assertTrue(res["ok"])
        mp = frappe.get_doc("Mobile Punch", res["punch"])
        self.assertEqual((mp.status, mp.site, mp.within_fence), ("Accepted", "ZZ Test Site", 1))
        self.assertLess(mp.distance_m, 5)
        self.assertIn("new_device", mp.flags_text)
        checkins = self.checkins()
        self.assertEqual(len(checkins), 1)
        self.assertEqual(checkins[0].device_id, "Mobile: ZZ Test Site")
        self.assertFalse(checkins[0].log_type)
        self.assertEqual(checkins[0].custom_mobile_punch, mp.name)
        self.assertEqual(mp.employee_checkin, checkins[0].name)
        self.assertAlmostEqual(checkins[0].custom_latitude, LAT, places=6)

    def test_second_punch_is_debounced(self):
        self.do_punch()
        res = self.do_punch()
        self.assertEqual(res["status"], "Accepted")
        self.assertTrue(res["duplicate"])
        self.assertEqual(len(self.checkins()), 1)
        self.assertIn("repeated_coordinates", frappe.db.get_value("Mobile Punch", res["punch"], "flags_text"))

    def test_outside_goes_to_review_then_approval_creates_the_checkin_at_the_original_time(self):
        res = self.do_punch(*FAR)
        self.assertEqual(res["status"], "Pending Review")
        self.assertFalse(res["ok"])
        self.assertEqual(self.checkins(), [])
        mp = frappe.get_doc("Mobile Punch", res["punch"])
        self.assertEqual(mp.within_fence, 0)
        self.assertGreater(mp.distance_m, 1000)

        out = review.review([mp.name], "approve", "ok")
        self.assertEqual(out["approved"], 1)
        mp.reload()
        self.assertEqual((mp.status, mp.reviewed_by), ("Accepted", "Administrator"))
        checkins = self.checkins()
        self.assertEqual(len(checkins), 1)
        self.assertEqual(str(checkins[0].time)[:19], str(mp.server_time)[:19])
        # a second review of the same punch does nothing
        self.assertEqual(review.review([mp.name], "approve")["skipped"], 1)
        self.assertEqual(len(self.checkins()), 1)

    def test_rejecting_a_review_creates_no_checkin(self):
        res = self.do_punch(*FAR)
        out = review.review([res["punch"]], "reject", "not at work")
        self.assertEqual(out["rejected"], 1)
        self.assertEqual(frappe.db.get_value("Mobile Punch", res["punch"], "status"), "Rejected")
        self.assertEqual(self.checkins(), [])

    def test_site_set_to_reject_refuses_outside(self):
        frappe.db.set_value("Attendance Site", self.site.name, "out_of_fence_action", "Reject")
        res = self.do_punch(*FAR)
        self.assertEqual(res["status"], "Rejected")
        self.assertIn("outside the allowed area", res["message"])
        self.assertEqual(self.checkins(), [])

    def test_poor_accuracy_is_rejected_with_a_retry_message(self):
        res = self.do_punch(accuracy=400)
        self.assertEqual(res["status"], "Rejected")
        self.assertIn("low_accuracy", frappe.db.get_value("Mobile Punch", res["punch"], "flags_text"))
        self.assertIn("try again", res["message"])
        self.assertEqual(self.checkins(), [])

    def test_replayed_assertion_is_refused(self):
        assertion = self.assertion()
        punch.submit(assertion, LAT, LNG, 10)
        with self.assertRaises(config.MobilePunchError):
            punch.submit(assertion, LAT, LNG, 10)

    def test_unissued_challenge_wrong_origin_and_unknown_credential(self):
        self.refused(challenge_b64="Zm9yZ2Vk")  # a challenge we never issued
        self.refused(origin="https://evil.test")
        stranger = SoftAuthenticator(seed="stranger")
        options = punch.issue_options()
        cred = stranger.assertion(challenge_b64=options["challenge"], rp_id=RP, origin=ORIGIN)
        with self.assertRaises(config.MobilePunchError):
            punch.submit(cred, LAT, LNG, 10)
        self.assertEqual(frappe.db.count("Mobile Punch", {"employee": self.emp}), 0)

    def test_a_user_handle_that_is_not_ours_is_refused(self):
        self.auth.user_handle = b"someone else's handle"
        self.refused()

    def test_disabled_passkey_left_employee_and_opt_out_are_refused(self):
        frappe.db.set_value("Employee Passkey", {"employee": self.emp}, "enabled", 0)
        self.refused()
        frappe.db.set_value("Employee Passkey", {"employee": self.emp}, "enabled", 1)
        frappe.db.set_value("Employee", self.emp, "custom_mobile_punch_allowed", 0)
        self.refused()
        frappe.db.set_value("Employee", self.emp, {"custom_mobile_punch_allowed": 1, "status": "Left"})
        self.refused()

    def test_switch_off_and_bad_coordinates(self):
        with self.assertRaises(config.MobilePunchError):
            punch.submit(self.assertion(), "abc", LNG, 10)
        with self.assertRaises(config.MobilePunchError):
            punch.submit(self.assertion(), 95, LNG, 10)
        frappe.db.set_single_value(config.SETTINGS, "enabled", 0)
        with self.assertRaises(config.MobilePunchError):
            self.do_punch()
        self.assertEqual(api.punch_options()["ok"], False)

    def test_sign_count_regression_flags_the_passkey_and_goes_to_review(self):
        self.do_punch(sign_count=10)
        res = self.do_punch(sign_count=4)
        self.assertEqual(res["status"], "Pending Review")
        self.assertIn("sign_count_regression", frappe.db.get_value("Mobile Punch", res["punch"], "flags_text"))
        self.assertEqual(frappe.db.get_value("Employee Passkey", {"employee": self.emp}, "flagged"), 1)

    def test_impossible_travel_goes_to_review(self):
        earlier = add_to_date(now_datetime(), minutes=-10)
        frappe.get_doc(
            {
                "doctype": "Mobile Punch", "employee": self.emp, "status": "Accepted", "site": self.site.name,
                "server_time": earlier, "latitude": FAR[0], "longitude": FAR[1], "accuracy": 10,
            }
        ).insert(ignore_permissions=True)
        res = self.do_punch()  # 11 km in 10 minutes is about 66 km/h, fine
        self.assertEqual(res["status"], "Accepted")
        frappe.db.set_value("Mobile Punch", res["punch"], "server_time", add_to_date(now_datetime(), hours=-1))
        frappe.db.set_single_value(config.SETTINGS, "max_speed_kmh", 20)
        frappe.get_doc(
            {
                "doctype": "Mobile Punch", "employee": self.emp, "status": "Accepted", "site": self.site.name,
                "server_time": add_to_date(now_datetime(), minutes=-1), "latitude": FAR[0], "longitude": FAR[1], "accuracy": 10,
            }
        ).insert(ignore_permissions=True)
        res = self.do_punch()
        self.assertEqual(res["status"], "Pending Review")
        self.assertIn("impossible_travel", frappe.db.get_value("Mobile Punch", res["punch"], "flags_text"))

    def test_site_restricted_to_listed_employees(self):
        self.site.restrict_employees = 1
        self.site.append("employees", {"employee": self.emps[1].name})
        self.site.save(ignore_permissions=True)
        res = self.do_punch()
        self.assertEqual(res["status"], "Rejected")
        self.assertIn("no_site", frappe.db.get_value("Mobile Punch", res["punch"], "flags_text"))
        self.site.append("employees", {"employee": self.emp})
        self.site.save(ignore_permissions=True)
        self.assertEqual(self.do_punch()["status"], "Accepted")

    def test_nearest_of_several_sites_is_chosen(self):
        frappe.get_doc(
            {"doctype": "Attendance Site", "site_name": "ZZ Far Site", "latitude": FAR[0], "longitude": FAR[1], "radius_m": 150}
        ).insert(ignore_permissions=True)
        res = self.do_punch(*FAR)
        self.assertEqual(res["site"], "ZZ Far Site")
        self.assertEqual(res["status"], "Accepted")


class TestMaintenanceAndEndpoints(MobileCase):
    def test_leaving_disables_passkeys_on_update_and_in_the_daily_job(self):
        doc = frappe.get_doc("Employee", self.emp)
        doc.status = "Left"
        maintenance.revoke_on_employee_update(doc)
        self.assertEqual(frappe.db.get_value("Employee Passkey", {"employee": self.emp}, "enabled"), 0)
        frappe.db.set_value("Employee Passkey", {"employee": self.emp}, "enabled", 1)
        frappe.db.set_value("Employee", self.emp, "status", "Inactive")
        maintenance.revoke_inactive_passkeys()
        self.assertEqual(frappe.db.get_value("Employee Passkey", {"employee": self.emp}, "enabled"), 0)
        # an Active employee keeps their phone
        other = self.emps[1].name
        self.enrol_phone(other, SoftAuthenticator(seed="keeps"))
        maintenance.revoke_inactive_passkeys()
        self.assertEqual(frappe.db.get_value("Employee Passkey", {"employee": other}, "enabled"), 1)

    def test_purge_blanks_old_coordinates_and_keeps_the_result(self):
        old = frappe.get_doc(
            {
                "doctype": "Mobile Punch", "employee": self.emp, "status": "Accepted", "site": self.site.name,
                "server_time": add_to_date(now_datetime(), days=-120), "latitude": LAT, "longitude": LNG,
                "accuracy": 8, "distance_m": 3, "within_fence": 1,
            }
        ).insert(ignore_permissions=True)
        recent = self.do_punch()
        maintenance.purge_old_coordinates()
        old.reload()
        self.assertEqual((old.latitude, old.longitude, old.accuracy), (0, 0, 0))
        self.assertEqual((old.coordinates_purged, old.within_fence, old.distance_m, old.site), (1, 1, 3, self.site.name))
        kept = frappe.get_doc("Mobile Punch", recent["punch"])
        self.assertEqual(kept.coordinates_purged, 0)
        self.assertAlmostEqual(kept.latitude, LAT, places=6)

    def test_endpoints_are_reserved_for_hr_and_wrapped_errors(self):
        res = frappe.get_doc({"doctype": "Mobile Punch", "employee": self.emp, "status": "Pending Review", "server_time": now_datetime()}).insert(ignore_permissions=True)
        frappe.set_user("Guest")
        try:
            with self.assertRaises(frappe.PermissionError):
                api.review_punches(json.dumps([res.name]), "approve")
            with self.assertRaises(frappe.PermissionError):
                api.issue_enrolment_link(self.emp)
            with self.assertRaises(frappe.PermissionError):
                api.pending_review_count()
            self.assertFalse(api.enrol_start(token="nope")["ok"])
            self.assertFalse(api.punch_submit(credential="{}", latitude=1, longitude=1, accuracy=1)["ok"])
            self.assertFalse(api.punch_submit(credential="[]", latitude=1, longitude=1, accuracy=1)["ok"])
            self.assertTrue(api.status()["enabled"])
        finally:
            frappe.set_user("Administrator")
        self.assertGreaterEqual(api.pending_review_count(), 1)
        self.assertIn("url", api.issue_enrolment_link(self.emp))

    def test_settings_origin_and_rp_id(self):
        self.assertEqual((config.get_origin(), config.get_rp_id()), (ORIGIN, RP))
        frappe.db.set_single_value(config.SETTINGS, "origin", "https://x.example.org:8443/")
        self.assertEqual((config.get_origin(), config.get_rp_id()), ("https://x.example.org:8443", "x.example.org"))

    def test_challenge_is_single_use(self):
        config.store_challenge("abc", {"purpose": "punch"})
        self.assertEqual(config.consume_challenge("abc"), {"purpose": "punch"})
        self.assertIsNone(config.consume_challenge("abc"))
        self.assertIsNone(config.consume_challenge("never-stored"))

    def test_hooks_are_registered(self):
        from biometric_integration import hooks

        self.assertIn(
            "biometric_integration.biometric_integration.mobile.maintenance.revoke_on_employee_update",
            hooks.doc_events["Employee"]["on_update"],
        )
        daily = hooks.scheduler_events["daily"]
        self.assertIn("biometric_integration.biometric_integration.mobile.maintenance.purge_old_coordinates", daily)
        self.assertIn("biometric_integration.biometric_integration.mobile.maintenance.revoke_inactive_passkeys", daily)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("site")
    parser.add_argument("-v", dest="verbose", action="store_true")
    parser.add_argument("-k", dest="pattern")
    args = parser.parse_args()

    frappe.init(site=args.site, sites_path=os.getcwd())
    frappe.connect()
    real_commit = frappe.db.commit
    frappe.db.commit = _refuse_commit
    try:
        suite = unittest.TestSuite()
        for case in (TestEnrolment, TestPunch, TestMaintenanceAndEndpoints):
            for t in unittest.defaultTestLoader.loadTestsFromTestCase(case):
                if not args.pattern or args.pattern.lower() in t.id().lower():
                    suite.addTest(t)
        result = unittest.TextTestRunner(verbosity=2 if args.verbose else 1).run(suite)
    finally:
        frappe.db.commit = real_commit
        frappe.db.rollback()
        frappe.destroy()
    sys.exit(0 if result.wasSuccessful() else 1)


if __name__ == "__main__":
    main()
