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
from unittest import mock

import frappe
from frappe.utils import add_to_date, now_datetime

from biometric_integration.biometric_integration.mobile import api, config, door, enrol, maintenance, punch, review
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


class TestDoor(MobileCase):
    """Phone door unlock: passkey + GPS at the door + the door's own access rules."""

    def setUp(self):
        super().setUp()
        frappe.db.set_single_value(config.SETTINGS, "door_unlock_enabled", 1)
        self.dev = self.make_door("ZZ Gate", LAT, LNG)
        self.pulse = mock.patch(
            "biometric_integration.biometric_integration.doctype.biometric_device.biometric_device.BiometricDevice._pulse_relay",
            autospec=True,
        ).start()
        self.addCleanup(mock.patch.stopall)

    def make_door(self, name, lat, lng, **kw):
        return self.make_device(
            name,
            allow_phone_unlock=1,
            phone_unlock_label=name,
            phone_unlock_latitude=lat,
            phone_unlock_longitude=lng,
            phone_unlock_radius_m=30,
            phone_unlock_max_accuracy_m=30,
            **kw,
        )

    def door_assertion(self, **overrides):
        options = door.issue_options()
        self.counter += 1
        args = {"challenge_b64": options["challenge"], "rp_id": RP, "origin": ORIGIN, "sign_count": self.counter}
        args.update(overrides)
        return self.auth.assertion(**args)

    def open(self, lat=LAT, lng=LNG, accuracy=8, **overrides):
        return door.unlock(self.door_assertion(**overrides), lat, lng, accuracy)

    def logs(self, status=None):
        filters = {"device": self.dev.name, "access_method": "Mobile Passkey"}
        if status:
            filters["status"] = status
        return frappe.get_all("Door Access Log", filters=filters, fields=["name", "status", "employee", "details"])

    def test_opens_at_the_door_and_logs_without_coordinates(self):
        result = self.open()
        self.assertTrue(result["ok"])
        self.assertEqual(self.pulse.call_count, 1)
        rows = self.logs("Granted")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].employee, self.emp)
        self.assertNotIn(str(LAT)[:6], rows[0].details)
        self.assertIn("accuracy", rows[0].details)

    def test_switches_off_and_per_door_flag(self):
        frappe.db.set_single_value(config.SETTINGS, "door_unlock_enabled", 0)
        with self.assertRaises(config.MobilePunchError):
            self.open()
        frappe.db.set_single_value(config.SETTINGS, "door_unlock_enabled", 1)
        frappe.db.set_value("Biometric Device", self.dev.name, "allow_phone_unlock", 0)
        with self.assertRaises(config.MobilePunchError):
            self.open()
        self.assertEqual(self.pulse.call_count, 0)

    def test_too_far_or_too_imprecise_never_pulses(self):
        with self.assertRaises(config.MobilePunchError):
            self.open(lat=LAT + 0.001)  # about 110 m
        with self.assertRaises(config.MobilePunchError):
            self.open(accuracy=80)
        self.assertEqual(self.pulse.call_count, 0)

    def test_employee_not_on_the_access_list_is_denied_and_logged(self):
        device = frappe.get_doc("Biometric Device", self.dev.name)
        device.allow_all_active_employees = 0
        device.append("allowed_employees", {"employee": self.emps[1].name})
        device.save(ignore_permissions=True)
        with self.assertRaises(config.MobilePunchError):
            self.open()
        self.assertEqual(self.pulse.call_count, 0)
        self.assertEqual(len(self.logs("Denied")), 1)
        # a listed employee gets in
        device.append("allowed_employees", {"employee": self.emp})
        device.save(ignore_permissions=True)
        self.assertTrue(self.open()["ok"])

    def test_opt_out_is_refused(self):
        frappe.db.set_value("Employee", self.emp, "custom_mobile_punch_allowed", 0)
        with self.assertRaises(config.MobilePunchError):
            self.open()
        self.assertEqual(self.pulse.call_count, 0)

    def test_relay_failure_is_reported_and_logged(self):
        self.pulse.side_effect = RuntimeError("relay down")
        with self.assertRaises(config.MobilePunchError) as ctx:
            self.open()
        self.assertIn("did not respond", str(ctx.exception))
        self.assertEqual(len(self.logs("Denied")), 1)
        self.assertEqual(len(self.logs("Granted")), 0)

    def test_nearest_door_wins(self):
        other = self.make_door("ZZ Shutter", LAT + 0.0001, LNG)  # about 11 m north
        result = self.open(lat=LAT + 0.00009)  # closer to the shutter
        self.assertEqual(result["door"], "ZZ Shutter")
        self.assertEqual(self.pulse.call_args[0][0].name, other.name)

    def test_a_punch_challenge_cannot_open_a_door_and_the_reverse(self):
        punch_assertion = self.assertion()
        with self.assertRaises(config.MobilePunchError):
            door.unlock(punch_assertion, LAT, LNG, 8)
        with self.assertRaises(config.MobilePunchError):
            punch.submit(self.door_assertion(), LAT, LNG, 8)
        self.assertEqual(self.pulse.call_count, 0)

    def test_replay_is_refused(self):
        assertion = self.door_assertion()
        self.assertTrue(door.unlock(assertion, LAT, LNG, 8)["ok"])
        with self.assertRaises(config.MobilePunchError):
            door.unlock(assertion, LAT, LNG, 8)
        self.assertEqual(self.pulse.call_count, 1)

    def test_clock_far_off_is_refused(self):
        with self.assertRaises(config.MobilePunchError):
            door.unlock(self.door_assertion(), LAT, LNG, 8, client_time="2020-01-01T00:00:00Z")

    def test_shift_gate(self):
        class Shift:
            def __init__(self, active):
                self.active = active

            def is_active_now(self, dt_obj=None):
                return (self.active, "closed" if not self.active else None)

        device = frappe._dict(allow_all_active_employees=0)
        device.allowed_employees = [frappe._dict(employee=self.emp, access_shift="S1")]
        device.allowed_access_roles = []
        employee = frappe._dict(name=self.emp, custom_biometric_access_roles=[])
        for active, expected in ((True, True), (False, False)):
            with mock.patch("frappe.get_cached_doc", return_value=Shift(active)):
                self.assertEqual(door.shift_allows(device, employee)[0], expected)
        device.allowed_employees = [frappe._dict(employee=self.emp, access_shift=None)]
        self.assertTrue(door.shift_allows(device, employee)[0])  # a row with no shift is open all day
        device.allow_all_active_employees = 1
        self.assertTrue(door.shift_allows(device, employee)[0])

    def test_one_passkey_is_throttled(self):
        for _i in range(punch.MAX_ATTEMPTS_PER_MINUTE):
            self.open()
        with self.assertRaises(config.MobilePunchError) as ctx:
            self.open()
        self.assertIn("Too many", str(ctx.exception))

    def denied_reasons(self):
        return [row.details for row in self.logs("Denied")]

    def test_refusals_at_the_door_are_logged_without_coordinates(self):
        with self.assertRaises(config.MobilePunchError):
            self.open(accuracy=40)  # worse than the door's 30 m
        rows = self.denied_reasons()
        self.assertEqual(len(rows), 1)
        self.assertIn("GPS too imprecise", rows[0])
        self.assertIn("accuracy about 40 m", rows[0])
        self.assertNotIn(str(LAT)[:6], rows[0])
        self.assertEqual(self.pulse.call_count, 0)
        self.assertEqual(self.logs("Denied")[0].employee, self.emp)

    def test_far_away_attempts_are_not_logged(self):
        with self.assertRaises(config.MobilePunchError):
            self.open(lat=LAT + 0.001)  # about 110 m
        self.assertEqual(self.logs(), [])

    def test_computer_clock_and_opt_out_refusals_at_the_door_are_logged(self):
        with self.assertRaises(config.MobilePunchError):
            door.unlock(self.door_assertion(), LAT, LNG, 8, user_agent=TestDesktopAgents.WINDOWS)
        with self.assertRaises(config.MobilePunchError):
            door.unlock(self.door_assertion(), LAT, LNG, 8, client_time="2020-01-01T00:00:00Z")
        frappe.db.set_value("Employee", self.emp, "custom_mobile_punch_allowed", 0)
        with self.assertRaises(config.MobilePunchError):
            self.open()
        text = " | ".join(self.denied_reasons())
        for reason in (door.REASON_COMPUTER, door.REASON_CLOCK, door.REASON_NOT_ALLOWED):
            self.assertIn(reason, text)
        self.assertEqual(len(self.logs("Denied")), 3)

    def test_a_cloned_passkey_at_the_door_is_logged_and_flagged(self):
        passkey = frappe.get_all("Employee Passkey", filters={"employee": self.emp}, pluck="name")[0]
        frappe.db.set_value("Employee Passkey", passkey, "sign_count", 50)
        with self.assertRaises(config.MobilePunchError):
            self.open(sign_count=1)
        self.assertIn(door.REASON_COUNTER, " ".join(self.denied_reasons()))
        self.assertEqual(frappe.db.get_value("Employee Passkey", passkey, "flagged"), 1)
        self.assertEqual(self.pulse.call_count, 0)

    def test_refusals_before_we_know_the_door_are_not_logged(self):
        with self.assertRaises(config.MobilePunchError):
            door.unlock({}, LAT, LNG, 8)  # no usable passkey
        with self.assertRaises(config.MobilePunchError):
            door.unlock(self.assertion(), LAT, LNG, 8)  # a punch challenge, not a door one
        self.assertEqual(self.logs(), [])

    def test_the_daily_note_ignores_technical_refusals(self):
        from biometric_integration.biometric_integration.access_log import log_door_event
        from biometric_integration.biometric_integration.mobile import alerts

        for _i in range(3):
            log_door_event(device=self.dev.name, status="Denied", access_method="Mobile Passkey", employee=self.emp, details="Phone unlock refused (GPS too imprecise), about 20 m")
        self.assertIsNone(alerts.door_digest())
        for _i in range(3):
            log_door_event(device=self.dev.name, status="Denied", access_method="Mobile Passkey", employee=self.emp, details="Phone unlock refused (not on this door's access list), about 20 m")
        self.assertIn("3 phone door unlock(s) refused", alerts.door_digest())

    def test_endpoints_status_and_guest_access(self):
        frappe.set_user("Guest")
        try:
            self.assertTrue(api.status()["doors"])
            self.assertTrue(api.door_options()["ok"])
            self.assertFalse(api.door_unlock(credential="{}", latitude=1, longitude=1, accuracy=1)["ok"])
        finally:
            frappe.set_user("Administrator")
        frappe.db.set_single_value(config.SETTINGS, "door_unlock_enabled", 0)
        self.assertFalse(api.status()["doors"])
        self.assertFalse(api.door_options()["ok"])


class TestReportAndForms(MobileCase):
    def test_summary_report_counts_by_status(self):
        from biometric_integration.biometric_integration.report.mobile_punch_summary import mobile_punch_summary as rep

        self.do_punch()
        self.do_punch(lat=FAR[0], lng=FAR[1])
        today = frappe.utils.today()
        columns, rows = rep.execute({"from_date": today, "to_date": today, "employee": self.emp})
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0].total, rows[0].accepted, rows[0].pending), (2, 1, 1))
        columns, rows = rep.execute({"from_date": today, "to_date": today, "group_by": "Employee and Day"})
        self.assertIn("day", [c["fieldname"] for c in columns])
        self.assertTrue(rows)

    def test_workspace_has_a_pending_count_shortcut(self):
        path = os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "..", "workspace", "biometric_integration", "biometric_integration.json"
        )
        data = json.load(open(path, encoding="utf8"))
        shortcut = next(s for s in data["shortcuts"] if s["label"] == "Pending Punches")
        self.assertEqual(json.loads(shortcut["stats_filter"]), {"status": "Pending Review"})
        self.assertIn("Pending Punches", data["content"])


class TestAlerts(MobileCase):
    """HR hears about punches that need review; the employee hears the decision."""

    def make_user(self, email, roles):
        user = frappe.get_doc(
            {"doctype": "User", "email": email, "first_name": "ZZ", "send_welcome_email": 0, "enabled": 1}
        )
        user.insert(ignore_permissions=True)
        for role in roles:
            user.append("roles", {"role": role})
        user.save(ignore_permissions=True)
        return user.name

    def notes(self, user, document_name=None):
        filters = {"for_user": user, "document_type": "Mobile Punch"}
        if document_name:
            filters["document_name"] = document_name
        return frappe.get_all("Notification Log", filters=filters, fields=["name", "subject", "document_name"])

    def setUp(self):
        super().setUp()
        self.hr = self.make_user("zz.hr.alerts@example.com", ["HR Manager"])
        self.staff = self.make_user("zz.staff.alerts@example.com", ["Employee"])

    def test_settings_never_saved_use_the_documented_defaults(self):
        # a fresh site has no stored row for the Single, and Frappe would read 0 for every number and tick
        frappe.db.sql("delete from `tabSingles` where doctype = %s", config.SETTINGS)
        self.assertFalse(config.is_enabled())
        self.assertEqual(config.get_setting("cooldown_minutes", 5), 5)
        self.assertEqual(config.get_setting("gps_retention_days", 90), 90)
        self.assertEqual(config.get_setting("max_speed_kmh", 150), 150)
        self.assertEqual(config.get_setting("notify_hr_on_review", 1), 1)
        frappe.db.set_single_value(config.SETTINGS, "gps_retention_days", 30)
        self.assertEqual(config.get_setting("gps_retention_days", 90), 30)
        frappe.db.set_single_value(config.SETTINGS, "notify_hr_on_review", 0)
        self.assertEqual(config.get_setting("notify_hr_on_review", 1), 0)

    def test_pending_punch_alerts_hr_without_coordinates(self):
        result = self.do_punch(lat=FAR[0], lng=FAR[1])
        self.assertEqual(result["status"], "Pending Review")
        rows = self.notes(self.hr, result["punch"])
        self.assertEqual(len(rows), 1)
        self.assertIn("ZZ Test Site", rows[0].subject)
        self.assertNotIn(str(FAR[0])[:5], rows[0].subject)

    def test_accepted_punch_sends_no_alert(self):
        result = self.do_punch()
        self.assertEqual(result["status"], "Accepted")
        self.assertEqual(self.notes(self.hr, result["punch"]), [])

    def test_hr_alert_can_be_switched_off(self):
        frappe.db.set_single_value(config.SETTINGS, "notify_hr_on_review", 0)
        result = self.do_punch(lat=FAR[0], lng=FAR[1])
        self.assertEqual(self.notes(self.hr, result["punch"]), [])

    def test_employee_with_a_login_hears_the_decision(self):
        frappe.db.set_value("Employee", self.emp, "user_id", self.staff)
        result = self.do_punch(lat=FAR[0], lng=FAR[1])
        review.review([result["punch"]], "approve", "Visited the supplier")
        rows = self.notes(self.staff, result["punch"])
        self.assertEqual(len(rows), 1)
        self.assertIn("approved", rows[0].subject)
        self.assertIn("Visited the supplier", rows[0].subject)

    def test_rejection_and_a_failure_in_alerts_do_not_break_the_review(self):
        frappe.db.set_value("Employee", self.emp, "user_id", self.staff)
        result = self.do_punch(lat=FAR[0], lng=FAR[1])
        from biometric_integration.biometric_integration.mobile import alerts

        with mock.patch.object(alerts, "_log", side_effect=RuntimeError("boom")) as patched:
            alerts.notify_decision(frappe._dict(name=result["punch"], employee=self.emp, server_time=now_datetime()), "Rejected", "Administrator")
            self.assertTrue(patched.called)
        counts = review.review([result["punch"]], "reject")
        self.assertEqual(counts["rejected"], 1)
        self.assertIn("rejected", self.notes(self.staff, result["punch"])[0].subject)


class TestExtras(MobileCase):
    """History, punch requests without GPS, shared-phone check, revoke all, door digest."""

    def history_assertion(self):
        options = punch.issue_options(purpose="history")
        self.counter += 1
        return self.auth.assertion(challenge_b64=options["challenge"], rp_id=RP, origin=ORIGIN, sign_count=self.counter)

    def request(self, reason="Basement store, no signal", **kw):
        return punch.request_without_gps(self.assertion(), reason, **kw)

    def test_history_lists_punches_without_coordinates_and_needs_its_own_challenge(self):
        self.do_punch()
        self.do_punch(lat=FAR[0], lng=FAR[1])
        result = punch.recent_history(self.history_assertion())
        self.assertTrue(result["ok"])
        self.assertEqual([p["status"] for p in result["punches"]], ["Pending Review", "Accepted"])
        self.assertTrue(all("latitude" not in p and "longitude" not in p for p in result["punches"]))
        with self.assertRaises(config.MobilePunchError):
            punch.recent_history(self.assertion())  # a punch challenge is not a history challenge

    def test_request_without_gps_goes_to_review_and_approval_makes_the_checkin(self):
        result = self.request()
        self.assertEqual(result["status"], "Pending Review")
        row = frappe.get_doc("Mobile Punch", result["punch"])
        self.assertIn("no_gps", row.flags_text)
        self.assertEqual(row.request_reason, "Basement store, no signal")
        self.assertFalse(row.site)
        self.assertEqual(self.checkins(), [])
        review.review([row.name], "approve")
        checkins = self.checkins()
        self.assertEqual(len(checkins), 1)
        self.assertEqual(checkins[0].device_id, "Mobile")

    def test_request_rules(self):
        with self.assertRaises(config.MobilePunchError):
            self.request(reason="x")
        frappe.db.set_single_value(config.SETTINGS, "max_no_gps_requests_per_day", 2)
        self.request()
        self.request()
        with self.assertRaises(config.MobilePunchError):
            self.request()
        frappe.db.set_single_value(config.SETTINGS, "allow_no_gps_requests", 0)
        with self.assertRaises(config.MobilePunchError):
            self.request()

    def test_a_request_without_gps_is_not_used_as_the_last_known_position(self):
        self.request()
        result = self.do_punch()
        self.assertEqual(result["status"], "Accepted")
        self.assertNotIn("impossible_travel", frappe.db.get_value("Mobile Punch", result["punch"], "flags_text") or "")

    def test_one_phone_punching_for_two_people_is_held_for_review(self):
        second_auth = SoftAuthenticator(seed="buddy")
        self.enrol_phone(self.emps[1].name, second_auth)
        first = punch.submit(self.assertion(), LAT, LNG, 9, ip="10.0.0.5", user_agent="Mobile Safari UA-1")
        self.assertEqual(first["status"], "Accepted")
        options = punch.issue_options()
        assertion = second_auth.assertion(challenge_b64=options["challenge"], rp_id=RP, origin=ORIGIN, sign_count=1)
        second = punch.submit(assertion, LAT, LNG, 9, ip="10.0.0.5", user_agent="Mobile Safari UA-1")
        self.assertEqual(second["status"], "Pending Review")
        self.assertIn("shared_phone", frappe.db.get_value("Mobile Punch", second["punch"], "flags_text"))
        # a different fix, even next to the first, is a different phone
        options = punch.issue_options()
        assertion = second_auth.assertion(challenge_b64=options["challenge"], rp_id=RP, origin=ORIGIN, sign_count=2)
        third = punch.submit(assertion, LAT + 0.00002, LNG, 9, ip="10.0.0.5", user_agent="Mobile Safari UA-1")
        self.assertNotIn("shared_phone", frappe.db.get_value("Mobile Punch", third["punch"], "flags_text") or "")

    def test_shared_phone_is_a_blocking_flag_and_pure_flag_logic(self):
        from biometric_integration.biometric_integration.mobile import geo

        self.assertIn("shared_phone", geo.collect_flags(shared_phone=True))
        self.assertTrue(geo.has_blocking_flag(["shared_phone"]))
        self.assertEqual(geo.decide_status(True, "Review", ["shared_phone"]), "Pending Review")

    def test_revoke_all_phones_disables_every_passkey_and_leaves_a_comment(self):
        self.enrol_phone(self.emp, SoftAuthenticator(seed="spare"), label="Spare phone")
        self.assertEqual(api.revoke_all_phones(self.emp)["revoked"], 2)
        self.assertEqual(frappe.db.count("Employee Passkey", {"employee": self.emp, "enabled": 1}), 0)
        self.assertTrue(frappe.db.exists("Comment", {"reference_doctype": "Employee", "reference_name": self.emp, "content": ["like", "%phones revoked%"]}))
        self.refused()
        frappe.set_user("Guest")
        try:
            with self.assertRaises(frappe.PermissionError):
                api.revoke_all_phones(self.emp)
        finally:
            frappe.set_user("Administrator")

    def test_door_digest_reports_odd_hours_unlocks_once_there_is_something(self):
        from biometric_integration.biometric_integration.access_log import log_door_event
        from biometric_integration.biometric_integration.mobile import alerts

        hr = frappe.get_doc({"doctype": "User", "email": "zz.digest.hr@example.com", "first_name": "ZZ", "send_welcome_email": 0}).insert(ignore_permissions=True)
        hr.add_roles("HR Manager")
        dev = self.make_device("ZZ Digest Door")
        self.assertIsNone(alerts.door_digest())  # nothing yet
        log_door_event(device=dev.name, status="Granted", access_method="Mobile Passkey", employee=self.emp, employee_name="ZZ Person")
        hour = now_datetime().hour
        frappe.db.set_single_value(config.SETTINGS, "door_quiet_from_hour", (hour - 1) % 24)
        frappe.db.set_single_value(config.SETTINGS, "door_quiet_to_hour", (hour + 1) % 24)
        subject = alerts.door_digest()
        self.assertIn("1 phone door unlock", subject)
        self.assertIn(frappe.db.get_value("Employee", self.emp, "employee_name"), subject)
        self.assertTrue(frappe.get_all("Notification Log", filters={"for_user": hr.name, "document_type": "Door Access Log"}))
        frappe.db.set_single_value(config.SETTINGS, "door_digest_enabled", 0)
        self.assertIsNone(alerts.door_digest())

    def test_settings_have_no_time_fields_because_frappe_v14_ignores_their_defaults(self):
        meta = frappe.get_meta(config.SETTINGS)
        self.assertEqual([f.fieldname for f in meta.fields if f.fieldtype == "Time"], [])
        for fieldname, expected in (("door_quiet_from_hour", "22"), ("door_quiet_to_hour", "5")):
            self.assertEqual(str(meta.get_field(fieldname).default), expected)

    def test_equal_quiet_hours_fall_back_to_the_default_window(self):
        from datetime import time

        from biometric_integration.biometric_integration.mobile import alerts

        frappe.db.sql("delete from `tabSingles` where doctype = %s and field like 'door_quiet%%'", config.SETTINGS)
        self.assertEqual(alerts.quiet_window(), (time(22, 0), time(5, 0)))
        frappe.db.set_single_value(config.SETTINGS, "door_quiet_from_hour", 0)
        frappe.db.set_single_value(config.SETTINGS, "door_quiet_to_hour", 0)
        self.assertEqual(alerts.quiet_window(), (time(22, 0), time(5, 0)))
        frappe.db.set_single_value(config.SETTINGS, "door_quiet_from_hour", 23)
        frappe.db.set_single_value(config.SETTINGS, "door_quiet_to_hour", 6)
        self.assertEqual(alerts.quiet_window(), (time(23, 0), time(6, 0)))

    def test_quiet_hours_window_may_wrap_midnight(self):
        from datetime import datetime, time

        from biometric_integration.biometric_integration.mobile import alerts

        night = (time(22, 0), time(5, 0))
        self.assertTrue(alerts._in_quiet_hours(datetime(2026, 1, 1, 23, 30), *night))
        self.assertTrue(alerts._in_quiet_hours(datetime(2026, 1, 1, 4, 59), *night))
        self.assertFalse(alerts._in_quiet_hours(datetime(2026, 1, 1, 12, 0), *night))
        self.assertFalse(alerts._in_quiet_hours(datetime(2026, 1, 1, 5, 0), *night))


class TestLanguages(MobileCase):
    def tearDown(self):
        frappe.local.lang = "en"
        frappe.form_dict.pop("lang", None)
        frappe.form_dict.pop("token", None)
        super().tearDown()

    def test_every_page_and_server_message_has_all_three_translations(self):
        import csv
        import re

        from biometric_integration.biometric_integration.mobile import i18n

        base = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "translations")
        wanted = set(i18n.CLIENT_STRINGS)
        mobile_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "mobile")
        for name in ("punch.py", "door.py", "enrol.py", "api.py"):
            source = open(os.path.join(mobile_dir, name), encoding="utf8").read()
            for found in re.findall(r'_\(\s*"((?:[^"\\]|\\.)*)"', source):
                if not any(note in found for note in ("passkey(s)", "Only an Active employee", "the most allowed")):  # shown to HR in the desk, not on the phone
                    wanted.add(found.replace('\\"', '"'))
        wanted.add(config.GENERIC_FAILURE)
        for lang in ("ar", "hi", "ur"):
            with open(os.path.join(base, lang + ".csv"), encoding="utf8", newline="") as handle:
                table = {row[0]: row[1] for row in csv.reader(handle) if len(row) >= 2}
            missing = sorted(s for s in wanted if not table.get(s))
            self.assertEqual(missing, [], f"{lang} is missing translations")
            for source, translated in table.items():
                self.assertEqual(source.count("{0}"), translated.count("{0}"), f"{lang}: placeholder differs in {source!r}")
                self.assertEqual(source.count("{1}"), translated.count("{1}"), f"{lang}: placeholder differs in {source!r}")

    def test_the_phone_gets_messages_and_notice_in_its_language(self):
        frappe.translate.clear_cache()
        frappe.form_dict.lang = "ar"
        frappe.form_dict.token = "not-a-link"
        result = api.enrol_start()
        self.assertFalse(result["ok"])
        self.assertNotEqual(result["message"], "This link is not valid or has expired. Ask HR for a new one.")
        self.assertIn("الرابط", result["message"])
        status = api.status()
        self.assertTrue(status["consent"]["version"].endswith("/ar"))
        self.assertIn("هاتفك", status["consent"]["text"])
        frappe.form_dict.lang = "hi"
        self.assertTrue(api.status()["consent"]["version"].endswith("/hi"))
        frappe.form_dict.lang = "en"
        self.assertEqual(api.status()["consent"]["version"], config.CONSENT_VERSION)
        frappe.form_dict.lang = "fr"  # unsupported: falls back to English
        self.assertEqual(api.status()["consent"]["version"], config.CONSENT_VERSION)

    def test_a_translation_record_in_the_desk_overrides_the_notice(self):
        frappe.translate.clear_cache()
        frappe.get_doc(
            {"doctype": "Translation", "language": "ur", "source_text": config.CONSENT_TEXT, "translated_text": "ZZ counsel wording"}
        ).insert(ignore_permissions=True)
        frappe.translate.clear_cache()
        frappe.form_dict.lang = "ur"
        self.assertEqual(api.status()["consent"]["text"], "ZZ counsel wording")

    def test_the_page_is_translated_and_right_to_left_for_arabic_and_urdu(self):
        import json

        from biometric_integration.www import punch as page

        frappe.translate.clear_cache()
        frappe.set_user("Guest")
        self.addCleanup(frappe.set_user, "Administrator")
        for lang, direction in (("ar", "rtl"), ("ur", "rtl"), ("hi", "ltr"), ("en", "ltr"), ("xx", "ltr")):
            frappe.form_dict.lang = lang
            context = frappe._dict()
            page.get_context(context)
            self.assertEqual(context.dir, direction)
            strings = json.loads(context.i18n_json)
            if lang in ("ar", "ur", "hi"):
                self.assertNotEqual(strings["Punch"], "Punch")
            else:
                self.assertEqual(strings["Punch"], "Punch")
        frappe.local.lang = "en"


class TestTimezones(MobileCase):
    """A server whose operating-system timezone differs from the site's must not make honest clocks look wrong."""

    def setUp(self):
        super().setUp()
        import time

        old_tz = os.environ.get("TZ")
        old_site_tz = frappe.db.get_single_value("System Settings", "time_zone")
        os.environ["TZ"] = "UTC"
        time.tzset()
        frappe.db.set_single_value("System Settings", "time_zone", "Asia/Dubai")  # +04:00, no daylight saving
        frappe.cache().delete_value("time_zone")

        def restore():
            if old_tz is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = old_tz
            time.tzset()
            frappe.cache().delete_value("time_zone")

        self.addCleanup(restore)
        self.addCleanup(frappe.db.set_single_value, "System Settings", "time_zone", old_site_tz)

    def phone_now(self):
        from datetime import datetime

        return datetime.utcnow().isoformat() + "Z"

    def test_an_honest_phone_clock_is_not_flagged_on_a_server_in_another_timezone(self):
        result = punch.submit(self.assertion(), LAT, LNG, 9, client_time=self.phone_now())
        self.assertEqual(result["status"], "Accepted")
        self.assertNotIn("clock_skew", frappe.db.get_value("Mobile Punch", result["punch"], "flags_text") or "")

    def test_the_stored_client_time_is_in_site_time_and_a_wrong_clock_is_still_caught(self):
        from datetime import datetime, timedelta

        result = punch.submit(self.assertion(), LAT, LNG, 9, client_time=self.phone_now())
        row = frappe.db.get_value("Mobile Punch", result["punch"], ["client_time", "server_time"], as_dict=True)
        self.assertLess(abs((row.server_time - row.client_time).total_seconds()), 120)
        late = (datetime.utcnow() - timedelta(minutes=10)).isoformat() + "Z"
        again = punch.submit(self.assertion(), LAT, LNG + 0.00001, 9, client_time=late)
        self.assertIn("clock_skew", frappe.db.get_value("Mobile Punch", again["punch"], "flags_text"))

    def test_a_door_unlock_is_not_refused_for_an_honest_clock(self):
        frappe.db.set_single_value(config.SETTINGS, "door_unlock_enabled", 1)
        device = self.make_device(
            "ZZ TZ Gate",
            allow_phone_unlock=1,
            phone_unlock_label="ZZ TZ Gate",
            phone_unlock_latitude=LAT,
            phone_unlock_longitude=LNG,
            phone_unlock_radius_m=30,
            phone_unlock_max_accuracy_m=30,
        )
        with mock.patch(
            "biometric_integration.biometric_integration.doctype.biometric_device.biometric_device.BiometricDevice._pulse_relay",
            autospec=True,
        ) as pulse:
            options = door.issue_options()
            self.counter += 1
            assertion = self.auth.assertion(challenge_b64=options["challenge"], rp_id=RP, origin=ORIGIN, sign_count=self.counter)
            result = door.unlock(assertion, LAT, LNG, 8, client_time=self.phone_now())
        self.assertTrue(result["ok"])
        self.assertEqual(pulse.call_count, 1)
        self.assertEqual(device.name, pulse.call_args[0][0].name)


class TestDesktopAgents:
    IPHONE = "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
    WINDOWS = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"
    MAC = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Safari/605.1.15"


class TestDesktop(MobileCase):
    """A computer's browser can fake a location far more easily than a phone."""

    IPHONE = TestDesktopAgents.IPHONE
    WINDOWS = TestDesktopAgents.WINDOWS
    MAC = TestDesktopAgents.MAC

    def punch_as(self, agent, **kw):
        self.counter += 1
        options = punch.issue_options()
        assertion = self.auth.assertion(challenge_b64=options["challenge"], rp_id=RP, origin=ORIGIN, sign_count=self.counter)
        return punch.submit(assertion, LAT, LNG, 9, user_agent=agent, **kw)

    def flags(self, result):
        return frappe.db.get_value("Mobile Punch", result["punch"], "flags_text") or ""

    def test_default_sends_a_computer_to_review_and_a_phone_through(self):
        phone = self.punch_as(self.IPHONE)
        self.assertEqual(phone["status"], "Accepted")
        self.assertNotIn("desktop_browser", self.flags(phone))
        frappe.db.set_value("Mobile Punch", phone["punch"], "server_time", frappe.utils.add_to_date(now_datetime(), minutes=-30))
        computer = self.punch_as(self.WINDOWS)
        self.assertEqual(computer["status"], "Pending Review")
        self.assertIn("desktop_browser", self.flags(computer))

    def test_allow_records_the_flag_but_accepts(self):
        frappe.db.set_single_value(config.SETTINGS, "desktop_browser_action", "Allow")
        result = self.punch_as(self.WINDOWS)
        self.assertEqual(result["status"], "Accepted")
        self.assertIn("desktop_browser", self.flags(result))

    def test_refuse_asks_for_the_phone_and_creates_no_checkin(self):
        frappe.db.set_single_value(config.SETTINGS, "desktop_browser_action", "Refuse")
        result = self.punch_as(self.WINDOWS)
        self.assertEqual(result["status"], "Rejected")
        self.assertIn("phone", result["message"])
        self.assertEqual(self.checkins(), [])

    def test_unknown_browser_and_the_mobile_hint(self):
        self.assertNotIn("desktop_browser", self.flags(self.punch_as(None)))
        frappe.db.set_value("Mobile Punch", frappe.get_all("Mobile Punch", pluck="name")[0], "server_time", frappe.utils.add_to_date(now_datetime(), minutes=-30))
        hinted = self.punch_as(self.WINDOWS, ua_mobile="true")
        self.assertNotIn("desktop_browser", self.flags(hinted))

    def test_an_ipad_in_desktop_mode_passes_with_touch_but_a_mac_does_not(self):
        self.assertNotIn("desktop_browser", self.flags(self.punch_as(self.MAC, touch_points="5")))
        frappe.db.sql("update `tabMobile Punch` set server_time = %s", frappe.utils.add_to_date(now_datetime(), minutes=-30))
        self.assertIn("desktop_browser", self.flags(self.punch_as(self.MAC, touch_points="0")))

    def test_a_request_without_gps_from_a_computer_records_both_flags(self):
        result = punch.request_without_gps(self.assertion(), "No signal in the store", user_agent=self.WINDOWS)
        self.assertIn("no_gps", self.flags(result))
        self.assertIn("desktop_browser", self.flags(result))

    def test_the_default_action_when_settings_were_never_saved(self):
        frappe.db.sql("delete from `tabSingles` where doctype = %s", config.SETTINGS)
        self.assertEqual(punch.desktop_action(), "Send to review")

    def test_the_page_script_sends_its_hints_through_the_endpoint(self):
        frappe.form_dict.touch_points = "5"
        frappe.form_dict.ua_mobile = "true"
        self.addCleanup(frappe.form_dict.pop, "touch_points", None)
        self.addCleanup(frappe.form_dict.pop, "ua_mobile", None)
        self.assertEqual(api._device(), {"touch_points": "5", "ua_mobile": "true"})

    def test_doors_are_refused_from_a_computer_unless_allowed(self):
        frappe.db.set_single_value(config.SETTINGS, "door_unlock_enabled", 1)
        self.make_device(
            "ZZ Desk Gate",
            allow_phone_unlock=1,
            phone_unlock_label="ZZ Desk Gate",
            phone_unlock_latitude=LAT,
            phone_unlock_longitude=LNG,
            phone_unlock_radius_m=30,
            phone_unlock_max_accuracy_m=30,
        )

        def attempt(agent):
            options = door.issue_options()
            self.counter += 1
            assertion = self.auth.assertion(challenge_b64=options["challenge"], rp_id=RP, origin=ORIGIN, sign_count=self.counter)
            return door.unlock(assertion, LAT, LNG, 8, user_agent=agent)

        with mock.patch(
            "biometric_integration.biometric_integration.doctype.biometric_device.biometric_device.BiometricDevice._pulse_relay",
            autospec=True,
        ) as pulse:
            with self.assertRaises(config.MobilePunchError) as ctx:
                attempt(self.WINDOWS)
            self.assertIn("phone", str(ctx.exception))
            self.assertEqual(pulse.call_count, 0)
            self.assertTrue(attempt(self.IPHONE)["ok"])
            frappe.db.set_single_value(config.SETTINGS, "desktop_browser_action", "Allow")
            self.assertTrue(attempt(self.WINDOWS)["ok"])
            self.assertEqual(pulse.call_count, 2)


class TestEnrolmentLinkAndAlert(MobileCase):
    def hr_user(self):
        user = frappe.get_doc({"doctype": "User", "email": "zz.enrol.hr@example.com", "first_name": "ZZ", "send_welcome_email": 0}).insert(ignore_permissions=True)
        user.add_roles("HR Manager")
        return user.name

    def hours_left(self, link):
        return (frappe.utils.get_datetime(link["expires_on"]) - now_datetime()).total_seconds() / 3600

    def test_migrate_stores_defaults_for_fields_added_after_the_settings_were_saved(self):
        frappe.db.sql("delete from `tabSingles` where doctype = %s", config.SETTINGS)
        frappe.db.set_single_value(config.SETTINGS, "enabled", 1)  # an earlier choice that must survive
        frappe.db.set_single_value(config.SETTINGS, "cooldown_minutes", 9)
        config.fill_missing_defaults()
        stored = {row[0]: row[1] for row in frappe.db.sql("select field, value from `tabSingles` where doctype = %s", config.SETTINGS)}
        self.assertEqual(stored["enrol_link_hours"], "4")
        self.assertEqual(stored["notify_hr_on_enrolment"], "1")
        self.assertEqual(stored["desktop_browser_action"], "Send to review")
        self.assertEqual(stored["door_quiet_from_hour"], "22")
        self.assertEqual(stored["max_devices_per_employee"], "3")
        self.assertEqual((stored["enabled"], stored["cooldown_minutes"]), ("1", "9"))
        self.assertNotIn("origin", stored)  # no default, nothing invented
        config.fill_missing_defaults()  # a second run changes nothing
        self.assertEqual(frappe.db.get_single_value(config.SETTINGS, "cooldown_minutes"), 9)

    def test_the_hook_is_registered(self):
        from biometric_integration import hooks

        self.assertIn("biometric_integration.biometric_integration.mobile.config.fill_missing_defaults", hooks.after_migrate)

    def test_a_link_lives_four_hours_unless_the_setting_says_otherwise(self):
        frappe.db.sql("delete from `tabSingles` where doctype = %s and field = 'enrol_link_hours'", config.SETTINGS)
        self.assertAlmostEqual(self.hours_left(enrol.issue_link(self.emps[1].name)), 4, delta=0.05)
        frappe.db.set_single_value(config.SETTINGS, "enrol_link_hours", 2)
        self.assertAlmostEqual(self.hours_left(enrol.issue_link(self.emps[2].name)), 2, delta=0.05)

    def test_zero_and_silly_values_are_handled(self):
        frappe.db.set_single_value(config.SETTINGS, "enrol_link_hours", 0)
        self.assertEqual(enrol.link_valid_hours(), 4)
        frappe.db.set_single_value(config.SETTINGS, "enrol_link_hours", -5)
        self.assertEqual(enrol.link_valid_hours(), 4)
        frappe.db.set_single_value(config.SETTINGS, "enrol_link_hours", 500)
        self.assertEqual(enrol.link_valid_hours(), 72)

    def test_an_expired_link_is_refused(self):
        link = enrol.issue_link(self.emps[1].name)
        token = link["url"].split("enrol=")[1]
        row = enrol.get_valid_link(token)
        frappe.db.set_value("Passkey Enrolment Link", row.name, "expires_on", frappe.utils.add_to_date(now_datetime(), minutes=-1))
        with self.assertRaises(config.MobilePunchError):
            enrol.get_valid_link(token)

    def test_hr_is_told_who_enrolled_which_phone_without_the_link(self):
        hr = self.hr_user()
        token, name = self.enrol_phone(self.emps[1].name, SoftAuthenticator(seed="third"), label="Karan's new phone")
        rows = frappe.get_all("Notification Log", filters={"for_user": hr, "document_type": "Employee Passkey"}, fields=["subject", "document_name"])
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].document_name, name)
        self.assertIn("Karan's new phone", rows[0].subject)
        self.assertIn(frappe.db.get_value("Employee", self.emps[1].name, "employee_name"), rows[0].subject)
        self.assertIn("a link from HR", rows[0].subject)
        self.assertNotIn(token, rows[0].subject)

    def test_the_enrolment_alert_can_be_switched_off(self):
        hr = self.hr_user()
        frappe.db.set_single_value(config.SETTINGS, "notify_hr_on_enrolment", 0)
        self.enrol_phone(self.emps[1].name, SoftAuthenticator(seed="fourth"))
        self.assertEqual(frappe.get_all("Notification Log", filters={"for_user": hr, "document_type": "Employee Passkey"}), [])

    def test_a_failing_alert_does_not_stop_the_enrolment(self):
        from biometric_integration.biometric_integration.mobile import alerts

        with mock.patch.object(alerts, "_log", side_effect=RuntimeError("boom")):
            self.hr_user()
            token, name = self.enrol_phone(self.emps[1].name, SoftAuthenticator(seed="fifth"))
        self.assertTrue(frappe.db.exists("Employee Passkey", name))


class TestDeviceLimit(MobileCase):
    """Most devices per employee."""

    def passkeys(self):
        return frappe.get_all("Employee Passkey", filters={"employee": self.emp}, fields=["name", "enabled"])

    def test_default_is_three_and_the_setting_is_clamped(self):
        frappe.db.sql("delete from `tabSingles` where doctype = %s and field = 'max_devices_per_employee'", config.SETTINGS)
        self.assertEqual(enrol.max_devices(), 3)
        for stored, expected in ((0, 3), (-2, 3), (1, 1), (7, 7), (50, 10)):
            frappe.db.set_single_value(config.SETTINGS, "max_devices_per_employee", stored)
            self.assertEqual(enrol.max_devices(), expected)

    def test_enrolment_stops_at_the_limit_and_a_revoked_device_makes_room(self):
        frappe.db.set_single_value(config.SETTINGS, "max_devices_per_employee", 2)
        self.enrol_phone(self.emp, SoftAuthenticator(seed="second device"), label="Second")  # 1 + 1 = 2
        with self.assertRaises(frappe.ValidationError):
            enrol.issue_link(self.emp)  # HR is told before a link is sent
        with self.assertRaises(config.MobilePunchError) as ctx:
            enrol.start(self.emp, enrol.PURPOSE_SELF)
        self.assertIn("most devices", str(ctx.exception))
        frappe.db.set_value("Employee Passkey", self.passkeys()[0].name, "enabled", 0)
        self.assertTrue(enrol.issue_link(self.emp)["url"])  # a disabled one no longer counts

    def test_two_links_used_at_the_same_moment_cannot_both_fit(self):
        frappe.db.set_single_value(config.SETTINGS, "max_devices_per_employee", 2)
        links = []
        for _i in range(2):
            token = enrol.issue_link(self.emp)["url"].split("enrol=")[1]
            row = enrol.get_valid_link(token)
            links.append((row, enrol.start(self.emp, enrol.PURPOSE_LINK, row.name)))
        first, second = links
        auth_a, auth_b = SoftAuthenticator(seed="race a"), SoftAuthenticator(seed="race b")
        credential_a = auth_a.registration(challenge_b64=first[1]["options"]["challenge"], rp_id=RP, origin=ORIGIN)
        credential_b = auth_b.registration(challenge_b64=second[1]["options"]["challenge"], rp_id=RP, origin=ORIGIN)
        enrol.finish(credential_a, enrol.PURPOSE_LINK, employee=self.emp, link_name=first[0].name, device_label="A", consent=True)
        with self.assertRaises(config.MobilePunchError):
            enrol.finish(credential_b, enrol.PURPOSE_LINK, employee=self.emp, link_name=second[0].name, device_label="B", consent=True)
        self.assertEqual(len([p for p in self.passkeys() if p.enabled]), 2)

    def test_a_link_passed_around_enrols_only_one_device_even_if_two_finish_together(self):
        # both people got a challenge from the same link before either finished; the page's own
        # "is the link still valid" check has already passed for both, so enrol.finish itself must refuse
        token = enrol.issue_link(self.emp)["url"].split("enrol=")[1]
        row = enrol.get_valid_link(token)
        first = enrol.start(self.emp, enrol.PURPOSE_LINK, row.name)
        second = enrol.start(self.emp, enrol.PURPOSE_LINK, row.name)
        auth_a, auth_b = SoftAuthenticator(seed="shared link a"), SoftAuthenticator(seed="shared link b")
        credential_a = auth_a.registration(challenge_b64=first["options"]["challenge"], rp_id=RP, origin=ORIGIN)
        credential_b = auth_b.registration(challenge_b64=second["options"]["challenge"], rp_id=RP, origin=ORIGIN)
        before = frappe.db.count("Employee Passkey", {"employee": self.emp})
        enrol.finish(credential_a, enrol.PURPOSE_LINK, employee=self.emp, link_name=row.name, device_label="A", consent=True)
        with self.assertRaises(config.MobilePunchError):
            enrol.finish(credential_b, enrol.PURPOSE_LINK, employee=self.emp, link_name=row.name, device_label="B", consent=True)
        self.assertEqual(frappe.db.count("Employee Passkey", {"employee": self.emp}), before + 1)

    def test_the_limit_is_per_employee(self):
        frappe.db.set_single_value(config.SETTINGS, "max_devices_per_employee", 1)
        self.assertTrue(enrol.issue_link(self.emps[1].name)["url"])  # someone else is not affected

    def test_the_new_wording_and_the_alert_say_device(self):
        hr = frappe.get_doc({"doctype": "User", "email": "zz.limit.hr@example.com", "first_name": "ZZ", "send_welcome_email": 0}).insert(ignore_permissions=True)
        hr.add_roles("HR Manager")
        self.enrol_phone(self.emps[1].name, SoftAuthenticator(seed="wording"), label="Tablet")
        subject = frappe.get_all("Notification Log", filters={"for_user": hr.name, "document_type": "Employee Passkey"}, pluck="subject")[0]
        self.assertTrue(subject.startswith("Device enrolled:"))
        self.assertIn("Tablet", subject)
        meta = frappe.get_meta(config.SETTINGS)
        self.assertIn("Device", meta.get_field("notify_hr_on_enrolment").label)
        self.assertIn("Devices", meta.get_field("max_devices_per_employee").label)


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
        for case in (TestEnrolment, TestPunch, TestMaintenanceAndEndpoints, TestDoor, TestReportAndForms, TestAlerts, TestExtras, TestLanguages, TestTimezones, TestDesktop, TestEnrolmentLinkAndAlert, TestDeviceLimit):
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
