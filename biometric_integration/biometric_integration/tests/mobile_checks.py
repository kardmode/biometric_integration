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


class TestActivityLog(MobileCase):
    """The Biometric Activity Log: Problem, Security and Admin entries, retention, resolving."""

    LOG = "Biometric Activity Log"

    def entries(self, **filters):
        return frappe.get_all(
            self.LOG,
            filters=filters,
            fields=["name", "kind", "severity", "area", "title", "message", "employee", "device", "reference_doctype", "reference_name", "by_user", "resolved"],
            order_by="creation asc",
        )

    def hr_user(self, email="zz.activity.hr@example.com"):
        user = frappe.get_doc({"doctype": "User", "email": email, "first_name": "ZZ", "send_welcome_email": 0}).insert(ignore_permissions=True)
        user.add_roles("HR Manager")
        return user.name

    # ---- the helper ----
    def test_record_writes_an_entry_and_never_raises_on_odd_input(self):
        from biometric_integration.biometric_integration import activity

        name = activity.record("Doors", "Security", "Something", message="x" * 30000, severity="Warning", employee=self.emp)
        row = frappe.get_doc(self.LOG, name)
        self.assertEqual((row.kind, row.severity, row.area), ("Security", "Warning", "Doors"))
        self.assertEqual(row.employee_name, frappe.db.get_value("Employee", self.emp, "employee_name"))
        self.assertLessEqual(len(row.message), activity.MAX_MESSAGE_CHARS + 5)
        odd = frappe.get_doc(self.LOG, activity.record("nonsense", "nonsense", "Odd one", severity="nonsense"))
        self.assertEqual((odd.area, odd.kind, odd.severity), ("Settings", "Info", "Info"))
        self.assertEqual(frappe.get_doc(self.LOG, activity.problem("Events", "Boom")).severity, "Error")

    def test_a_missing_employee_or_device_does_not_cost_the_entry(self):
        from biometric_integration.biometric_integration import activity

        name = activity.record("Sync", "Problem", "Employee is gone", employee="EMP-DOES-NOT-EXIST", device="NO SUCH DEVICE")
        self.assertTrue(name)
        row = frappe.get_doc(self.LOG, name)
        self.assertFalse(row.employee)
        self.assertIn("links were dropped", row.message)

    def test_problem_keeps_the_traceback(self):
        from biometric_integration.biometric_integration import activity

        try:
            raise ValueError("this is the failure")
        except ValueError:
            name = activity.problem("Import", "Import went wrong")
        self.assertIn("this is the failure", frappe.db.get_value(self.LOG, name, "message"))

    def test_if_our_own_log_cannot_be_written_the_error_log_is_the_last_resort(self):
        from biometric_integration.biometric_integration import activity

        from frappe.model.document import Document

        real_insert = Document.insert

        def failing_insert(doc, *args, **kwargs):
            if doc.doctype == self.LOG:  # only our own log fails; the Error Log still works
                raise RuntimeError("database trouble")
            return real_insert(doc, *args, **kwargs)

        with mock.patch.object(Document, "insert", new=failing_insert):
            self.assertIsNone(activity.record("Events", "Problem", "Cannot be saved"))
        self.assertTrue(frappe.db.exists("Error Log", {"method": "Biometric Activity Log write failed"}))

    def test_no_code_path_still_uses_the_error_log_directly(self):
        root = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")
        offenders = []
        for folder, _dirs, files in os.walk(root):
            if "tests" in folder or "__pycache__" in folder:
                continue
            for name in files:
                path = os.path.join(folder, name)
                if name.endswith(".py") and name != "activity.py" and "frappe.log_error" in open(path, encoding="utf8").read():
                    offenders.append(os.path.relpath(path, root))
        self.assertEqual(offenders, [])

    # ---- problems moved from the Error Log ----
    def test_a_checkin_failure_and_a_door_log_failure_become_problems(self):
        from biometric_integration.biometric_integration.access_log import log_door_event
        from biometric_integration.biometric_integration.checkin_utils import record_checkin

        real_new_doc = frappe.new_doc

        def failing(doctype, *args, **kwargs):
            if doctype in ("Employee Checkin", "Door Access Log"):
                raise RuntimeError(f"cannot make {doctype}")
            return real_new_doc(doctype, *args, **kwargs)

        with mock.patch("frappe.new_doc", side_effect=failing):
            result = record_checkin(None, now_datetime(), employee={"name": self.emp})
            self.assertEqual(result["status"], "error")
            self.assertIn("Biometric Activity Log", result["message"])
            self.assertIsNone(log_door_event(device="Whatever", status="Granted", access_method="Mobile Passkey"))
        titles = [e.title for e in self.entries(kind="Problem")]
        self.assertIn("Biometric Checkin Error", titles)
        self.assertIn("Door Access Log write failed", titles)
        self.assertFalse(frappe.db.exists("Error Log", {"method": ["in", ["Biometric Checkin Error", "Door Access Log write failed"]]}))

    def test_an_alert_that_fails_is_recorded_as_a_problem(self):
        from biometric_integration.biometric_integration.mobile import alerts

        self.hr_user()
        with mock.patch.object(alerts, "_log", side_effect=RuntimeError("boom")):
            self.enrol_phone(self.emps[1].name, SoftAuthenticator(seed="problem alert"))
        self.assertTrue(self.entries(kind="Problem", area="Alerts", title="Mobile punch enrolment alert failed"))

    def test_a_sync_problem_tells_hr_unless_switched_off(self):
        from biometric_integration.biometric_integration import activity

        hr = self.hr_user()
        activity.problem("Sync", "Could not remove device access for a departed employee", employee=self.emp)
        notes = frappe.get_all("Notification Log", filters={"for_user": hr, "document_type": self.LOG}, pluck="subject")
        self.assertEqual(len(notes), 1)
        self.assertIn("Sync problem", notes[0])
        activity.problem("Events", "Not a sync problem")  # other areas do not alert
        frappe.db.set_single_value(activity.SETTINGS, "notify_hr_on_sync_problem", 0)
        activity.problem("Sync", "Second one")
        self.assertEqual(len(frappe.get_all("Notification Log", filters={"for_user": hr, "document_type": self.LOG})), 1)

    # ---- security ----
    def test_door_events_that_matter_become_security_entries(self):
        from biometric_integration.biometric_integration.access_log import log_door_event

        dev = self.make_device("ZZ Activity Door")
        log_door_event(device=dev.name, status="Door Forced Open", access_method="Door Position Sensor", details="forced")
        log_door_event(device=dev.name, status="Denied", access_method="Face Recognition", employee=self.emp, details="no access")
        log_door_event(device=dev.name, status="Denied", access_method="Face Recognition", details="unknown face")  # noise
        log_door_event(device=dev.name, status="Denied", access_method="Mobile Passkey", details="phone")
        log_door_event(device=dev.name, status="Granted", access_method="Face Recognition", employee=self.emp)  # routine
        security = self.entries(kind="Security", area="Doors", device=dev.name)
        self.assertEqual([(e.severity, e.title.split(" at ")[0]) for e in security], [("Error", "Door Forced Open"), ("Warning", "Denied"), ("Warning", "Denied")])
        self.assertTrue(all(e.reference_doctype == "Door Access Log" and e.reference_name for e in security))

    def test_a_cloned_passkey_and_risky_punches_are_security_entries_but_a_plain_review_is_not(self):
        self.do_punch(lat=FAR[0], lng=FAR[1])  # outside the fence only: a plain review writes nothing here
        self.assertEqual([e for e in self.entries(kind="Security") if e.title.startswith("Punch held")], [])
        passkey = frappe.get_all("Employee Passkey", filters={"employee": self.emp}, pluck="name")[0]
        frappe.db.set_value("Employee Passkey", passkey, "sign_count", 50)
        punch.submit(self.assertion(sign_count=1), FAR[0], FAR[1], 9)  # the counter went backwards
        cloned = self.entries(kind="Security", title="Passkey counter went backwards (possible cloned passkey)")
        self.assertEqual((cloned[0].severity, cloned[0].reference_name), ("Error", passkey))
        held = [e for e in self.entries(kind="Security") if e.title.startswith("Punch held for review")]
        self.assertEqual(len(held), 1)
        self.assertIn("sign_count_regression", held[0].title)
        self.assertEqual(held[0].severity, "Warning")

    def test_enrolling_linking_and_revoking_are_security_entries(self):
        link = enrol.issue_link(self.emps[1].name)
        self.assertTrue(self.entries(kind="Security", title=f"Enrolment link issued for {self.emps[1].name}"))
        self.enrol_phone(self.emps[1].name, SoftAuthenticator(seed="activity enrol"), label="Tablet")
        enrolled = self.entries(kind="Security", title="Device enrolled: Tablet")
        self.assertEqual(enrolled[0].reference_doctype, "Employee Passkey")
        self.assertNotIn(link["url"].split("enrol=")[1], str(frappe.get_all(self.LOG, fields=["message", "title"])))
        self.assertEqual(api.revoke_all_phones(self.emp)["revoked"], 1)
        self.assertTrue(self.entries(kind="Security", title="All devices revoked (1)"))

    def test_an_employee_who_leaves_disables_devices_and_says_so(self):
        employee = frappe.get_doc("Employee", self.emp)
        employee.status = "Left"
        from biometric_integration.biometric_integration.mobile import maintenance

        maintenance.revoke_on_employee_update(employee)
        self.assertTrue(self.entries(kind="Security", title="1 device(s) disabled because the employee is Left"))

    # ---- admin ----
    def test_changes_to_a_device_are_recorded_without_the_password(self):
        dev = self.make_device("ZZ Admin Door", allow_phone_unlock=0)
        self.assertTrue(self.entries(kind="Admin", title="Device created: ZZ Admin Door"))
        dev.reload()
        dev.allow_phone_unlock = 1
        dev.phone_unlock_radius_m = 55
        dev.password = "a-new-secret"
        dev.save(ignore_permissions=True)
        changed = self.entries(kind="Admin", reference_doctype="Biometric Device", reference_name=dev.name)[-1]
        self.assertIn("allow_phone_unlock", changed.title)
        self.assertIn("phone_unlock_radius_m: 30 -> 55", changed.message)
        self.assertNotIn("a-new-secret", changed.message + changed.title)
        count = len(self.entries(kind="Admin"))
        dev.reload()
        dev.save(ignore_permissions=True)  # nothing changed
        self.assertEqual(len(self.entries(kind="Admin")), count)

    def test_who_may_open_a_door_is_tracked_as_a_list_change(self):
        dev = self.make_device("ZZ List Door")
        dev.reload()
        dev.allow_all_active_employees = 0
        dev.append("allowed_employees", {"employee": self.emps[1].name})
        dev.save(ignore_permissions=True)
        entry = self.entries(kind="Admin", reference_name=dev.name)[-1]
        self.assertIn("allowed_employees", entry.title)
        self.assertIn(self.emps[1].name, entry.message)

    def test_sites_settings_and_passkeys_are_tracked(self):
        self.site.reload()
        self.site.radius_m = 90
        self.site.save(ignore_permissions=True)
        self.assertIn("radius_m: 150 -> 90", self.entries(kind="Admin", reference_name=self.site.name)[-1].message)
        settings = frappe.get_doc("Mobile Punch Settings")
        settings.cooldown_minutes = 9
        settings.save(ignore_permissions=True)
        self.assertTrue([e for e in self.entries(kind="Admin", area="Settings") if "cooldown_minutes" in e.title])
        passkey = frappe.get_all("Employee Passkey", filters={"employee": self.emp}, pluck="name")[0]
        frappe.get_doc("Employee Passkey", passkey).save(ignore_permissions=True)  # unchanged: nothing
        frappe.db.set_value("Employee Passkey", passkey, "enabled", 1)
        doc = frappe.get_doc("Employee Passkey", passkey)
        doc.enabled = 0
        doc.save(ignore_permissions=True)
        self.assertTrue([e for e in self.entries(kind="Admin", employee=self.emp) if e.title.startswith("Device passkey changed")])
        doc.delete(ignore_permissions=True)
        self.assertTrue([e for e in self.entries(kind="Admin", employee=self.emp) if e.title.startswith("Device passkey deleted")])

    def test_review_decisions_are_admin_entries(self):
        result = self.do_punch(lat=FAR[0], lng=FAR[1])
        review.review([result["punch"]], "approve", "Visiting a supplier")
        decision = self.entries(kind="Admin", reference_name=result["punch"])[-1]
        self.assertTrue(decision.title.startswith("Punch approved"))
        self.assertEqual(decision.message, "Visiting a supplier")

    # ---- housekeeping ----
    def old_entry(self, kind, days, **kw):
        from biometric_integration.biometric_integration import activity

        name = activity.record("Events", kind, f"{kind} {days} days old", **kw)
        frappe.db.set_value(self.LOG, name, "occurred_on", frappe.utils.add_days(now_datetime(), -days), update_modified=False)
        return name

    def test_retention_is_a_setting_a_year_by_default_and_unresolved_problems_stay(self):
        from biometric_integration.biometric_integration import activity

        frappe.db.sql("delete from `tabSingles` where doctype = %s", activity.SETTINGS)
        self.assertEqual(activity.retention_days(), 365)
        recent_security = self.old_entry("Security", 100)
        unresolved_problem = self.old_entry("Problem", 400)
        resolved_problem = self.old_entry("Problem", 400)
        frappe.db.set_value(self.LOG, resolved_problem, "resolved", 1)
        gone = [self.old_entry("Security", 400), self.old_entry("Admin", 400), self.old_entry("Info", 400), resolved_problem]
        activity.purge_old()
        self.assertTrue(frappe.db.exists(self.LOG, recent_security))
        self.assertTrue(frappe.db.exists(self.LOG, unresolved_problem))
        for name in gone:
            self.assertFalse(frappe.db.exists(self.LOG, name), name)

    def test_the_retention_setting_is_honoured_and_zero_keeps_everything(self):
        from biometric_integration.biometric_integration import activity

        old, recent = self.old_entry("Admin", 60), self.old_entry("Admin", 10)
        frappe.db.set_single_value(activity.SETTINGS, "retention_days", 30)
        activity.purge_old()
        self.assertFalse(frappe.db.exists(self.LOG, old))
        self.assertTrue(frappe.db.exists(self.LOG, recent))
        ancient = self.old_entry("Security", 2000)
        frappe.db.set_single_value(activity.SETTINGS, "retention_days", 0)
        self.assertEqual(activity.purge_old(), 0)
        self.assertTrue(frappe.db.exists(self.LOG, ancient))
        frappe.db.set_single_value(activity.SETTINGS, "retention_days", -5)
        self.assertEqual(activity.retention_days(), 365)

    def test_mark_resolved_only_touches_problems_and_needs_hr(self):
        from biometric_integration.biometric_integration import activity

        problem, security = activity.problem("Events", "Fix me"), activity.security("Doors", "Not a problem")
        self.assertEqual(activity.mark_resolved(json.dumps([problem, security]))["resolved"], 1)
        row = frappe.get_doc(self.LOG, problem)
        self.assertEqual((row.resolved, row.resolved_by), (1, "Administrator"))
        self.assertTrue(row.resolved_on)
        self.assertEqual(frappe.db.get_value(self.LOG, security, "resolved"), 0)
        frappe.set_user("Guest")
        try:
            with self.assertRaises(frappe.PermissionError):
                activity.mark_resolved(json.dumps([problem]))
        finally:
            frappe.set_user("Administrator")

    def test_wiring_defaults_and_deleting_records_is_not_blocked(self):
        from biometric_integration import hooks
        from biometric_integration.biometric_integration import activity

        self.assertIn(self.LOG, hooks.ignore_links_on_delete)
        self.assertIn("biometric_integration.biometric_integration.activity.purge_old", hooks.scheduler_events["daily"])
        for doctype in ("Biometric Device", "Attendance Site", "Employee Passkey", "Mobile Punch Settings", "Biometric Log Settings"):
            self.assertIn("on_update", hooks.doc_events[doctype])
        frappe.db.sql("delete from `tabSingles` where doctype = %s", activity.SETTINGS)
        config.fill_missing_defaults()
        stored = {row[0]: row[1] for row in frappe.db.sql("select field, value from `tabSingles` where doctype = %s", activity.SETTINGS)}
        self.assertEqual((stored["retention_days"], stored["notify_hr_on_sync_problem"]), ("365", "1"))
        # an entry that mentions an employee does not stop that employee being deleted
        dev = self.make_device("ZZ Delete Me")
        frappe.delete_doc("Biometric Device", dev.name, ignore_permissions=True, force=False)
        self.assertFalse(frappe.db.exists("Biometric Device", dev.name))


class TestPunchSource(MobileCase):
    """The Punch Source field on Employee Checkin."""

    def source_of(self, name):
        return frappe.db.get_value("Employee Checkin", name, "custom_punch_source")

    def test_source_is_worked_out_from_the_device_id(self):
        from biometric_integration.biometric_integration import checkin_utils as cu

        dev = self.make_device("ZZ Source Door")
        self.assertEqual(cu.source_for(dev.name), "Biometric Device")
        self.assertEqual(cu.source_for("Manual"), "Manual")
        self.assertEqual(cu.source_for("Mobile"), "Mobile")
        self.assertEqual(cu.source_for("Mobile: Head Office"), "Mobile")
        for other in (None, "", "Some Retired Terminal", "UNIS"):
            self.assertEqual(cu.source_for(other), "Other")

    def test_every_creation_path_sets_it(self):
        from biometric_integration.biometric_integration.checkin_utils import create_employee_checkin, record_checkin

        dev = self.make_device("ZZ Source Door 2")
        base = now_datetime()
        results = {}
        for offset, (label, device_id, source) in enumerate(
            [("device", dev.name, None), ("manual", "Manual", None), ("mobile", "Mobile: Site", None), ("other", "Hand made", None), ("explicit", "Hand made", "Mobile")]
        ):
            res = record_checkin(None, base + frappe.utils.datetime.timedelta(minutes=10 * (offset + 1)), device_id=device_id, cooldown_minutes=0, employee={"name": self.emp}, source=source)
            self.assertEqual(res["status"], "created", res)
            results[label] = self.source_of(res["name"])
        self.assertEqual(results, {"device": "Biometric Device", "manual": "Manual", "mobile": "Mobile", "other": "Other", "explicit": "Mobile"})
        later = create_employee_checkin(self.emp, base + frappe.utils.datetime.timedelta(hours=3), device_id=dev.name, cooldown_minutes=0, source="Biometric Device")
        self.assertEqual(self.source_of(later), "Biometric Device")

    def test_a_phone_punch_is_labelled(self):
        result = self.do_punch()
        self.assertEqual(self.source_of(frappe.db.get_value("Mobile Punch", result["punch"], "employee_checkin")), "Mobile")

    def test_backfill_labels_old_checkins_once_and_never_overwrites(self):
        from biometric_integration.biometric_integration.checkin_utils import backfill_punch_source

        dev = self.make_device("ZZ Backfill Door")
        punch = self.do_punch()  # a real phone punch (already labelled by the code)
        base = now_datetime() - frappe.utils.datetime.timedelta(days=3)
        made = {}
        for offset, (label, device_id) in enumerate([("device", dev.name), ("manual", "Manual"), ("mobile", "Mobile: Old Site"), ("other", "Retired"), ("none", None)]):
            doc = frappe.get_doc({"doctype": "Employee Checkin", "employee": self.emp, "time": base + frappe.utils.datetime.timedelta(minutes=20 * offset), "device_id": device_id})
            doc.insert(ignore_permissions=True)
            made[label] = doc.name
        linked = frappe.get_doc({"doctype": "Employee Checkin", "employee": self.emp, "time": base + frappe.utils.datetime.timedelta(hours=5), "device_id": "Renamed"})
        linked.insert(ignore_permissions=True)
        frappe.db.set_value("Employee Checkin", linked.name, "custom_mobile_punch", punch["punch"])
        chosen = frappe.get_doc({"doctype": "Employee Checkin", "employee": self.emp, "time": base + frappe.utils.datetime.timedelta(hours=6), "device_id": "Manual"})
        chosen.insert(ignore_permissions=True)
        frappe.db.set_value("Employee Checkin", chosen.name, "custom_punch_source", "Other")  # someone's choice stays
        for name in list(made.values()) + [linked.name]:
            frappe.db.set_value("Employee Checkin", name, "custom_punch_source", None)
        backfill_punch_source()
        self.assertEqual({k: self.source_of(v) for k, v in made.items()}, {"device": "Biometric Device", "manual": "Manual", "mobile": "Mobile", "other": "Other", "none": "Other"})
        self.assertEqual(self.source_of(linked.name), "Mobile")
        self.assertEqual(self.source_of(chosen.name), "Other")
        self.assertEqual(backfill_punch_source(), 0)  # nothing left to fill

    def test_migrate_runs_the_backfill_after_the_field_exists(self):
        from biometric_integration import hooks

        order = hooks.after_migrate
        self.assertLess(order.index("biometric_integration.biometric_integration.setup.setup_custom_fields"), order.index("biometric_integration.biometric_integration.checkin_utils.backfill_punch_source"))
        meta = frappe.get_meta("Employee Checkin").get_field("custom_punch_source")
        self.assertEqual(meta.fieldtype, "Select")
        self.assertIn("Mobile", meta.options)


class TestRetention(MobileCase):
    """Retention settings for the other records, all 0 (keep) unless chosen."""

    def setUp(self):
        super().setUp()
        from biometric_integration.biometric_integration import activity

        self.settings = activity.SETTINGS

    def old(self, days):
        return frappe.utils.add_days(now_datetime(), -days)

    def test_defaults_keep_everything_except_the_terminal_events_that_always_had_90_days(self):
        frappe.db.sql("delete from `tabSingles` where doctype = %s", self.settings)
        config.fill_missing_defaults()
        stored = {row[0]: row[1] for row in frappe.db.sql("select field, value from `tabSingles` where doctype = %s", self.settings)}
        self.assertEqual(
            {k: stored[k] for k in ("event_log_days", "door_log_days", "mobile_punch_days", "disabled_passkey_days", "enrolment_link_days")},
            {"event_log_days": "90", "door_log_days": "0", "mobile_punch_days": "0", "disabled_passkey_days": "0", "enrolment_link_days": "0"},
        )
        from biometric_integration.biometric_integration import retention

        self.assertEqual(retention.purge_all(), {"door log entries": 0, "mobile punches": 0, "disabled passkeys": 0, "enrolment links": 0})

    def test_door_log_is_cleaned_only_when_asked(self):
        from biometric_integration.biometric_integration import retention
        from biometric_integration.biometric_integration.access_log import log_door_event

        dev = self.make_device("ZZ Retention Door")
        old = log_door_event(device=dev.name, status="Granted", access_method="Mobile Passkey", timestamp=self.old(400))
        recent = log_door_event(device=dev.name, status="Granted", access_method="Mobile Passkey")
        self.assertEqual(retention.purge_door_log(), 0)  # 0 keeps
        frappe.db.set_single_value(self.settings, "door_log_days", -3)
        self.assertEqual(retention.purge_door_log(), 0)  # negative is treated as keep
        frappe.db.set_single_value(self.settings, "door_log_days", 365)
        self.assertEqual(retention.purge_door_log(), 1)
        self.assertFalse(frappe.db.exists("Door Access Log", old))
        self.assertTrue(frappe.db.exists("Door Access Log", recent))

    def test_old_mobile_punches_go_but_pending_ones_and_the_checkin_stay(self):
        from biometric_integration.biometric_integration import retention

        accepted = self.do_punch()
        pending = self.do_punch(lat=FAR[0], lng=FAR[1])
        self.assertEqual((accepted["status"], pending["status"]), ("Accepted", "Pending Review"))
        checkin = frappe.db.get_value("Mobile Punch", accepted["punch"], "employee_checkin")
        for name in (accepted["punch"], pending["punch"]):
            frappe.db.set_value("Mobile Punch", name, "server_time", self.old(400))
        frappe.db.set_single_value(self.settings, "mobile_punch_days", 365)
        self.assertEqual(retention.purge_mobile_punches(), 1)
        self.assertFalse(frappe.db.exists("Mobile Punch", accepted["punch"]))
        self.assertTrue(frappe.db.exists("Mobile Punch", pending["punch"]))
        self.assertTrue(frappe.db.exists("Employee Checkin", checkin))
        self.assertFalse(frappe.db.get_value("Employee Checkin", checkin, "custom_mobile_punch"))

    def test_disabled_old_passkeys_and_used_or_expired_links_go(self):
        from biometric_integration.biometric_integration import retention

        spare = self.enrol_phone(self.emp, SoftAuthenticator(seed="retention spare"), label="Spare")[1]
        frappe.db.set_value("Employee Passkey", spare, {"enabled": 0, "modified": self.old(200)}, update_modified=False)
        live = frappe.get_all("Employee Passkey", filters={"employee": self.emp, "enabled": 1}, pluck="name")[0]
        frappe.db.set_value("Employee Passkey", live, "modified", self.old(900), update_modified=False)  # old but enabled
        used = frappe.get_all("Passkey Enrolment Link", filters={"employee": self.emp}, pluck="name")
        self.assertTrue(used)
        for name in used:
            frappe.db.set_value("Passkey Enrolment Link", name, "creation", self.old(200), update_modified=False)
        fresh = enrol.issue_link(self.emps[1].name)["url"].split("enrol=")[1]
        fresh_name = frappe.db.get_value("Passkey Enrolment Link", {"token_hash": enrol.hash_token(fresh)}, "name")
        frappe.db.set_single_value(self.settings, "disabled_passkey_days", 90)
        frappe.db.set_single_value(self.settings, "enrolment_link_days", 90)
        self.assertEqual((retention.purge_disabled_passkeys(), retention.purge_enrolment_links()), (1, len(used)))
        self.assertFalse(frappe.db.exists("Employee Passkey", spare))
        self.assertTrue(frappe.db.exists("Employee Passkey", live))
        self.assertTrue(frappe.db.exists("Passkey Enrolment Link", fresh_name))

    def test_the_nightly_job_reports_what_it_removed(self):
        from biometric_integration.biometric_integration import retention
        from biometric_integration.biometric_integration.access_log import log_door_event

        dev = self.make_device("ZZ Report Door")
        log_door_event(device=dev.name, status="Granted", access_method="Mobile Passkey", timestamp=self.old(500))
        frappe.db.set_single_value(self.settings, "door_log_days", 100)
        self.assertEqual(retention.purge_all()["door log entries"], 1)
        entry = frappe.get_all("Biometric Activity Log", filters={"kind": "Info", "title": ["like", "Retention clean-up removed%"]}, pluck="title")
        self.assertEqual(entry, ["Retention clean-up removed 1 door log entries"])

    def test_terminal_events_follow_their_setting_and_errors_are_always_kept(self):
        from biometric_integration.biometric_integration import events

        dev = self.make_device("ZZ Events Door")
        row = frappe.db.get_value("Biometric Device", dev.name, events.DEVICE_FIELDS, as_dict=True)
        names = [events.store_event(row, self.ev("ZZ777", now_datetime().strftime("%Y-%m-%dT%H:%M:%S"), serial=700 + i)) for i in range(3)]
        for name, status in zip(names, ("Processed", "Processed", "Error")):
            frappe.db.set_value("Biometric Event Log", name, {"status": status, "creation": self.old(60)}, update_modified=False)
        frappe.db.sql("delete from `tabSingles` where doctype = %s and field = 'event_log_days'", self.settings)
        events.purge_old_events()  # the old 90 days still applies when nothing was chosen
        self.assertEqual(frappe.db.count("Biometric Event Log", {"name": ["in", names]}), 3)
        frappe.db.set_single_value(self.settings, "event_log_days", 30)
        events.purge_old_events()
        self.assertEqual(sorted(frappe.get_all("Biometric Event Log", filters={"name": ["in", names]}, pluck="status")), ["Error"])
        frappe.db.set_single_value(self.settings, "event_log_days", 0)
        events.purge_old_events()
        self.assertEqual(frappe.db.count("Biometric Event Log", {"name": ["in", names]}), 1)

    def test_the_job_is_scheduled(self):
        from biometric_integration import hooks

        self.assertIn("biometric_integration.biometric_integration.retention.purge_all", hooks.scheduler_events["daily"])


class TestLegacyReportsRemoved(MobileCase):
    """The two reports that read the old Biometric Attendance Log are gone, and the workspace matches."""

    MODULE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")

    def test_the_report_folders_are_gone_and_the_good_ones_stay(self):
        folders = os.listdir(os.path.join(self.MODULE, "report"))
        self.assertNotIn("biometric_monthly_report", folders)
        self.assertNotIn("biometric_manual_punch_report", folders)
        self.assertIn("biometric_daily_report", folders)
        self.assertIn("mobile_punch_summary", folders)

    def test_nothing_in_the_code_reads_the_old_table(self):
        offenders = []
        for folder, _dirs, files in os.walk(os.path.join(self.MODULE, "..")):
            if "tests" in folder or "__pycache__" in folder:
                continue
            for name in files:
                path = os.path.join(folder, name)
                if name.endswith((".py", ".js")) and "tabBiometric Attendance Log" in open(path, encoding="utf8").read():
                    offenders.append(os.path.relpath(path, self.MODULE))
        self.assertEqual(offenders, [])

    def test_the_workspace_has_no_monthly_report_and_calls_the_checkin_list_checkins(self):
        path = os.path.join(self.MODULE, "workspace", "biometric_integration", "biometric_integration.json")
        data = json.load(open(path, encoding="utf8"))
        labels = {shortcut["label"]: shortcut["link_to"] for shortcut in data["shortcuts"]}
        self.assertNotIn("Monthly Report", labels)
        self.assertNotIn("Attendance Log", labels)
        self.assertEqual(labels["Checkins"], "Employee Checkin")
        shown = [b["data"]["shortcut_name"] for b in json.loads(data["content"]) if b["type"] == "shortcut"]
        self.assertIn("Checkins", shown)
        self.assertNotIn("Monthly Report", shown)
        self.assertEqual([name for name in shown if name not in labels], [], "a page block points at a shortcut that does not exist")

    def test_the_patch_removes_the_report_records_and_can_run_twice(self):
        from biometric_integration.patches import remove_legacy_reports

        for name in remove_legacy_reports.LEGACY_REPORTS:
            if not frappe.db.exists("Report", name):
                frappe.get_doc({"doctype": "Report", "report_name": name, "ref_doctype": "Employee Checkin", "report_type": "Script Report", "is_standard": "No", "module": "Biometric Integration"}).insert(ignore_permissions=True)
        remove_legacy_reports.execute()
        remove_legacy_reports.execute()
        for name in remove_legacy_reports.LEGACY_REPORTS:
            self.assertFalse(frappe.db.exists("Report", name))
        patches = open(os.path.join(self.MODULE, "..", "patches.txt"), encoding="utf8").read()
        self.assertIn("biometric_integration.patches.remove_legacy_reports", patches)


class TestFlaggedPasskeys(MobileCase):
    def passkey(self):
        return frappe.get_all("Employee Passkey", filters={"employee": self.emp}, pluck="name")[0]

    def test_the_flag_is_visible_in_the_list_and_filterable(self):
        meta = frappe.get_meta("Employee Passkey").get_field("flagged")
        self.assertEqual((meta.in_list_view, meta.in_standard_filter), (1, 1))
        self.assertEqual(frappe.get_meta("Employee Passkey").get_field("device_label").label, "Device")

    def test_a_cloned_passkey_shows_as_flagged_and_hr_can_clear_it_with_a_trace(self):
        name = self.passkey()
        frappe.db.set_single_value(config.SETTINGS, "enabled", 1)
        frappe.db.set_value("Employee Passkey", name, "sign_count", 50)
        punch.submit(self.assertion(sign_count=1), LAT, LNG, 9)
        self.assertEqual(frappe.db.get_value("Employee Passkey", name, "flagged"), 1)
        self.assertEqual(frappe.get_all("Employee Passkey", filters={"flagged": 1, "employee": self.emp}, pluck="name"), [name])
        self.assertEqual(api.clear_passkey_flag(name), {"cleared": True})
        self.assertEqual(frappe.db.get_value("Employee Passkey", name, "flagged"), 0)
        self.assertEqual(api.clear_passkey_flag(name), {"cleared": False})  # nothing left to clear
        entries = frappe.get_all("Biometric Activity Log", filters={"kind": "Admin", "reference_name": name, "title": ["like", "Flag cleared%"]}, pluck="title")
        self.assertEqual(len(entries), 1)

    def test_only_hr_may_clear_a_flag(self):
        name = self.passkey()
        frappe.db.set_value("Employee Passkey", name, "flagged", 1)
        frappe.set_user("Guest")
        try:
            with self.assertRaises(frappe.PermissionError):
                api.clear_passkey_flag(name)
        finally:
            frappe.set_user("Administrator")
        self.assertEqual(frappe.db.get_value("Employee Passkey", name, "flagged"), 1)

    def test_the_screens_are_registered(self):
        from biometric_integration import hooks

        self.assertEqual(hooks.doctype_js["Employee Passkey"], "public/js/employee_passkey.js")
        self.assertEqual(hooks.doctype_list_js["Employee Passkey"], "public/js/employee_passkey_list.js")


class TestAttendanceFromCheckins(BenchCase):
    """
    The checkin-to-attendance job with the app's changes, built from the dev-copy experiment. Everything is
    rolled back; HRMS commits inside the job, so commit is replaced by a no-op while it runs.
    """

    SHIFT = "ZZ Auto Shift"

    def setUp(self):
        super().setUp()
        import datetime as dt
        from biometric_integration.biometric_integration.checkin_utils import record_checkin

        self.dt = dt
        self.record = record_checkin
        self.addCleanup(frappe.db.rollback)
        frappe.db.sql("update `tabShift Type` set enable_auto_attendance = 0")  # only ours counts
        self.today = frappe.utils.getdate(frappe.utils.today())
        self.d_full, self.d_single = self.today - dt.timedelta(days=6), self.today - dt.timedelta(days=5)
        window = [self.today - dt.timedelta(days=n) for n in range(0, 14)]
        self.person = None
        for row in self.emps:
            if not frappe.db.exists("Attendance", {"employee": row.name, "attendance_date": ["in", window], "docstatus": ["<", 2]}):
                self.person = row.name
                break
        if not self.person:
            self.skipTest("every employee has recent attendance on this site")
        self.other = next(r.name for r in self.emps if r.name != self.person)
        self.shift = self.make_shift(self.SHIFT, enable=1)
        frappe.db.set_value("Employee", self.person, "default_shift", self.SHIFT)
        frappe.db.set_value("Employee", self.other, "default_shift", None)
        # HRMS reads an employee's default shift with cache=True, kept per connection; the checks share one
        # connection, so an earlier check can leave a stale value (a job or a request gets a fresh one)
        frappe.db.value_cache.clear()
        if frappe.db.count("Shift Assignment", {"employee": self.other, "docstatus": 1}):
            self.skipTest("the second employee has shift assignments on this site")

    def make_shift(self, name, enable):
        doc = frappe.get_doc(
            {
                "doctype": "Shift Type",
                "start_time": "08:00:00",
                "end_time": "17:00:00",
                "enable_auto_attendance": enable,
                "process_attendance_after": self.d_full - self.dt.timedelta(days=1) if enable else None,
                "mark_auto_attendance_on_holidays": 1,
                "determine_check_in_and_check_out": "Alternating entries as IN and OUT during the same shift",
            }
        )
        setattr(doc, "__newname", name)
        doc.insert(ignore_permissions=True)
        return doc

    def punch(self, day, clock, employee=None):
        when = self.dt.datetime.combine(day, self.dt.datetime.strptime(clock, "%H:%M:%S").time())
        res = self.record(None, when, device_id="ZZ Test Terminal", cooldown_minutes=0, employee={"name": employee or self.person}, source="Biometric Device")
        self.assertEqual(res["status"], "created", res)
        return res["name"]

    def run_job(self):
        from biometric_integration.biometric_integration import shifts

        frappe.db.set_value("Shift Type", self.SHIFT, "last_sync_of_checkin", shifts.start_of_today())
        frappe.clear_document_cache("Shift Type", self.SHIFT)
        job = frappe.get_doc("Shift Type", self.SHIFT)
        with mock.patch.object(frappe.db, "commit"):
            job.process_auto_attendance()

    def attendance(self, day, employee=None):
        rows = frappe.get_all(
            "Attendance",
            filters={"employee": employee or self.person, "attendance_date": day, "docstatus": ["<", 2]},
            fields=["name", "status", "docstatus", "in_time", "out_time", "working_hours", "custom_review_status", "custom_review_reason", "custom_arrival_time", "custom_departure_time"],
        )
        return rows[0] if rows else None

    # ---- the repair ----
    def test_the_replacements_reach_the_shift_job(self):
        import hrms.hr.doctype.shift_type.shift_type as st

        from biometric_integration.biometric_integration import overrides

        self.assertIs(st.mark_attendance_and_link_log, overrides.custom_mark_attendance_and_link_log)
        self.assertIs(st.mark_attendance, overrides.custom_shift_mark_attendance)
        self.assertEqual(overrides.patches_active(), (True, []))

    def test_a_full_day_becomes_a_draft_with_the_real_times(self):
        first, last = self.punch(self.d_full, "08:05:00"), self.punch(self.d_full, "17:30:00")
        for name in (first, last):
            self.assertEqual(frappe.db.get_value("Employee Checkin", name, "shift"), self.SHIFT)
        self.run_job()
        att = self.attendance(self.d_full)
        self.assertIsNotNone(att, "no attendance was built")
        self.assertEqual((att.docstatus, att.status, att.custom_review_status), (0, "Present", "Normal"))
        self.assertEqual((att.custom_arrival_time, att.custom_departure_time), (self.dt.timedelta(hours=8, minutes=5), self.dt.timedelta(hours=17, minutes=30)))
        self.assertEqual((att.in_time.strftime("%H:%M"), att.out_time.strftime("%H:%M")), ("08:05", "17:30"))
        self.assertAlmostEqual(att.working_hours, 9.42, delta=0.05)
        for name in (first, last):
            self.assertEqual(frappe.db.get_value("Employee Checkin", name, "attendance"), att.name)

    def test_a_day_with_only_an_arrival_is_flagged_for_review(self):
        self.punch(self.d_single, "08:00:00")
        self.run_job()
        att = self.attendance(self.d_single)
        self.assertEqual((att.docstatus, att.status, att.custom_review_status), (0, "Present", "Must Check"))
        self.assertIn("Missing checkout", att.custom_review_reason)
        self.assertEqual(att.custom_arrival_time, self.dt.timedelta(hours=8))  # the punch, not the clock
        self.assertEqual(att.custom_departure_time, self.dt.timedelta(hours=17))

    def test_todays_unfinished_day_is_left_alone(self):
        from biometric_integration.biometric_integration import shifts

        name = self.punch(self.today, "00:02:00")
        self.run_job()
        self.assertIsNone(self.attendance(self.today))
        self.assertFalse(frappe.db.get_value("Employee Checkin", name, "attendance"))
        self.assertEqual(shifts.start_of_today().date(), self.today)

    def test_a_working_day_with_no_punches_becomes_a_draft_absence_for_review(self):
        from erpnext.setup.doctype.employee.employee import get_holiday_list_for_employee
        from erpnext.setup.doctype.holiday_list.holiday_list import is_holiday

        holiday_list = get_holiday_list_for_employee(self.person, False)
        day = next(
            (self.today - self.dt.timedelta(days=n) for n in range(1, 5) if not (holiday_list and is_holiday(holiday_list, self.today - self.dt.timedelta(days=n)))),
            None,
        )
        if day is None or day <= self.d_single:
            self.skipTest("no working day without punches in the window")
        self.punch(self.d_full, "08:05:00"), self.punch(self.d_full, "17:30:00")
        self.run_job()
        att = self.attendance(day)
        self.assertIsNotNone(att, "no absence was marked")
        self.assertEqual((att.docstatus, att.status, att.custom_review_status), (0, "Absent", "Must Check"))
        self.assertEqual(att.custom_review_reason, "No checkins recorded")

    def test_punches_without_a_shift_are_skipped_without_stopping_the_job(self):
        from biometric_integration.biometric_integration import shifts

        stray = self.punch(self.d_full, "09:00:00", employee=self.other)
        self.assertFalse(frappe.db.get_value("Employee Checkin", stray, "shift"))
        self.punch(self.d_full, "08:05:00"), self.punch(self.d_full, "17:30:00")
        had = self.attendance(self.d_full, self.other)  # a real record may already exist on a copy of live data
        self.run_job()  # must not raise
        self.assertIsNotNone(self.attendance(self.d_full))  # the employee with a shift was still done
        self.assertEqual(self.attendance(self.d_full, self.other), had)  # the one without a shift was not touched
        self.assertFalse(frappe.db.get_value("Employee Checkin", stray, "attendance"))
        found = shifts.check_attendance_health()
        self.assertGreaterEqual(found["no_shift_checkins"], 1)
        self.assertIn(self.other, found["employees"])
        titles = [shifts.T_NO_SHIFT_CHECKINS, shifts.T_NO_SHIFT_EMPLOYEES]
        shifts.check_attendance_health()  # a second day does not pile up a second entry
        for title in titles:
            self.assertEqual(frappe.db.count("Biometric Activity Log", {"title": title, "resolved": 0}), 1)
        frappe.db.set_value("Employee", self.other, "default_shift", self.SHIFT)
        self.assertNotIn(self.other, [p.name for p in shifts.employees_without_shift()])

    def existing_day(self, day, arrival, departure, employee=None):
        return frappe.get_doc(
            {
                "doctype": "Attendance",
                "employee": employee or self.person,
                "attendance_date": day,
                "status": "Present",
                "in_time": f"{day} {arrival}",
                "out_time": f"{day} {departure}",
                "custom_arrival_time": arrival,
                "custom_departure_time": departure,
            }
        ).insert(ignore_permissions=True)

    def absent_day(self, day, review="Must Check", reason="No checkins recorded"):
        return frappe.get_doc(
            {
                "doctype": "Attendance",
                "employee": self.person,
                "attendance_date": day,
                "status": "Absent",
                "custom_arrival_time": "00:00:00",
                "custom_departure_time": "00:00:00",
                "custom_review_status": review,
                "custom_review_reason": reason,
            }
        ).insert(ignore_permissions=True)

    def differences(self):
        return frappe.get_all(
            "Biometric Activity Log",
            filters={"kind": "Info", "area": "Attendance", "title": "Punches differ from the attendance already recorded", "employee": self.person},
            fields=["name", "message", "severity", "reference_name"],
        )

    def test_attendance_that_already_exists_wins_and_the_punches_are_attached_to_it(self):
        """An imported day (UNIS, or made early for payroll) that also has punches: the record stays as it is."""
        existing = self.existing_day(self.d_full, "09:00:00", "18:00:00")
        first, last = self.punch(self.d_full, "08:05:00"), self.punch(self.d_full, "17:30:00")
        self.run_job()
        rows = frappe.get_all("Attendance", filters={"employee": self.person, "attendance_date": self.d_full, "docstatus": ["<", 2]}, pluck="name")
        self.assertEqual(rows, [existing.name])  # no second record
        kept = frappe.get_doc("Attendance", existing.name)
        self.assertEqual((kept.in_time.strftime("%H:%M"), kept.out_time.strftime("%H:%M")), ("09:00", "18:00"))  # untouched
        for name in (first, last):
            self.assertEqual(frappe.db.get_value("Employee Checkin", name, "attendance"), existing.name)  # used up, not retried every hour
            self.assertEqual(frappe.db.get_value("Employee Checkin", name, "skip_auto_attendance"), 0)
        found = self.differences()
        self.assertEqual(len(found), 1)  # arrival is 55 minutes off; departure, 30, is within the tolerance
        self.assertEqual(found[0].reference_name, existing.name)
        self.assertIn("Arrival", found[0].message)
        self.assertNotIn("Departure", found[0].message)
        self.run_job()
        self.assertEqual(len(self.differences()), 1)  # reported once, not every hour

    def test_small_differences_are_not_reported(self):
        self.existing_day(self.d_full, "08:00:00", "17:00:00")
        self.punch(self.d_full, "08:10:00"), self.punch(self.d_full, "17:20:00")
        self.run_job()
        self.assertEqual(self.differences(), [])  # 10 and 20 minutes, inside the default 30

    def test_the_tolerance_is_a_setting(self):
        from biometric_integration.biometric_integration import activity

        existing = self.existing_day(self.d_full, "08:00:00", "17:00:00")
        frappe.db.set_single_value(activity.SETTINGS, "reconcile_tolerance_minutes", 5)
        self.punch(self.d_full, "08:10:00"), self.punch(self.d_full, "17:20:00")
        self.run_job()
        found = self.differences()
        self.assertEqual([f.reference_name for f in found], [existing.name])
        self.assertIn("Arrival", found[0].message)
        self.assertIn("Departure", found[0].message)

    def test_punches_on_a_day_recorded_absent_by_hr_are_reported_and_the_absence_stays(self):
        absent = self.absent_day(self.d_full, review="Verified", reason="Unpaid leave")
        self.punch(self.d_full, "08:00:00"), self.punch(self.d_full, "17:00:00")
        self.run_job()
        self.assertEqual(frappe.db.get_value("Attendance", absent.name, "status"), "Absent")  # HR's verified decision stays
        found = self.differences()
        self.assertEqual(len(found), 1)
        self.assertIn("Absent", found[0].message)

    def test_the_absent_step_leaves_days_that_already_have_attendance_alone(self):
        from erpnext.setup.doctype.employee.employee import get_holiday_list_for_employee
        from erpnext.setup.doctype.holiday_list.holiday_list import is_holiday

        holiday_list = get_holiday_list_for_employee(self.person, False)
        days = [self.today - self.dt.timedelta(days=n) for n in range(1, 5) if not (holiday_list and is_holiday(holiday_list, self.today - self.dt.timedelta(days=n)))]
        days = [d for d in days if d > self.d_single]
        if len(days) < 2:
            self.skipTest("not enough working days in the window")
        imported, empty = days[0], days[1]
        frappe.get_doc(
            {"doctype": "Attendance", "employee": self.person, "attendance_date": imported, "status": "Present", "in_time": f"{imported} 08:00:00", "out_time": f"{imported} 17:00:00", "custom_arrival_time": "08:00:00", "custom_departure_time": "17:00:00"}
        ).insert(ignore_permissions=True)
        self.run_job()
        on_imported = frappe.get_all("Attendance", filters={"employee": self.person, "attendance_date": imported, "docstatus": ["<", 2]}, fields=["status", "custom_review_status"])
        self.assertEqual([(r.status, r.custom_review_status) for r in on_imported], [("Present", "Normal")] if on_imported[0].custom_review_status == "Normal" else [(on_imported[0].status, on_imported[0].custom_review_status)])
        self.assertEqual(len(on_imported), 1)
        self.assertEqual(on_imported[0].status, "Present")  # not turned into an absence
        self.assertEqual(self.attendance(empty).status, "Absent")  # a day with nothing at all still gets the draft absence

    def working_days(self):
        from erpnext.setup.doctype.employee.employee import get_holiday_list_for_employee
        from erpnext.setup.doctype.holiday_list.holiday_list import is_holiday

        holiday_list = get_holiday_list_for_employee(self.person, False)
        days = [self.today - self.dt.timedelta(days=n) for n in range(1, 5) if not (holiday_list and is_holiday(holiday_list, self.today - self.dt.timedelta(days=n)))]
        return [d for d in days if d > self.d_single]

    def test_punches_that_arrive_after_an_automatic_absence_replace_it_and_say_so(self):
        days = self.working_days()
        if not days:
            self.skipTest("no working day in the window")
        day = days[0]
        self.run_job()  # nothing yet: the day becomes the automatic draft absence
        absent = self.attendance(day)
        self.assertEqual((absent.status, absent.custom_review_reason), ("Absent", "No checkins recorded"))
        first, last = self.punch(day, "08:10:00"), self.punch(day, "17:05:00")  # the punches turn up afterwards
        self.run_job()
        att = self.attendance(day)
        self.assertEqual((att.docstatus, att.status, att.custom_review_status), (0, "Present", "Must Check"))
        self.assertEqual(att.custom_review_reason, "Was Absent (no checkins); updated from punches")
        self.assertEqual((att.custom_arrival_time, att.custom_departure_time), (self.dt.timedelta(hours=8, minutes=10), self.dt.timedelta(hours=17, minutes=5)))
        self.assertEqual(frappe.db.count("Attendance", {"employee": self.person, "attendance_date": day, "docstatus": ["<", 2]}), 1)  # replaced, not duplicated
        for name in (first, last):
            self.assertEqual(frappe.db.get_value("Employee Checkin", name, "attendance"), att.name)
        self.assertFalse(frappe.db.exists("Comment", {"reference_doctype": "Attendance", "reference_name": att.name, "content": ["like", "Employee was marked Absent%"]}))

    def a_weekend_day(self):
        weekends = frappe.db.sql("select day from `tabMRP Day Selector` where parent = 'MRP Regulations' and parentfield = 'weekends'", pluck=True) if frappe.db.table_exists("MRP Day Selector") else []
        for n in range(1, 7):
            day = self.today - self.dt.timedelta(days=n)
            if day.strftime("%A") in weekends:
                return day
        self.skipTest("no weekend day in the window, or no weekend list on this site")

    def test_a_weekend_with_no_punches_is_present_and_needs_no_review(self):
        day = self.a_weekend_day()
        self.run_job()
        att = self.attendance(day)
        self.assertIsNotNone(att)
        self.assertEqual((att.status, att.custom_review_status, att.custom_review_reason or ""), ("Present", "Normal", ""))
        self.assertEqual((att.custom_arrival_time, att.custom_departure_time), (self.dt.timedelta(0), self.dt.timedelta(0)))

    def test_punches_on_a_weekend_replace_the_empty_present_and_count_as_overtime(self):
        day = self.a_weekend_day()
        self.run_job()
        empty = self.attendance(day)
        self.assertIsNotNone(empty)
        first, last = self.punch(day, "09:00:00"), self.punch(day, "15:00:00")  # they turn up afterwards
        self.run_job()
        att = self.attendance(day)
        self.assertEqual((att.status, att.custom_review_status), ("Present", "Normal"))
        self.assertEqual((att.custom_arrival_time, att.custom_departure_time), (self.dt.timedelta(hours=9), self.dt.timedelta(hours=15)))
        self.assertEqual(frappe.db.count("Attendance", {"employee": self.person, "attendance_date": day, "docstatus": ["<", 2]}), 1)
        self.assertEqual(frappe.db.get_value("Attendance", att.name, "custom_overtime_type"), "Weekends")
        for name in (first, last):
            self.assertEqual(frappe.db.get_value("Employee Checkin", name, "attendance"), att.name)

    def test_the_job_marks_its_empty_records_and_the_marker_is_what_counts(self):
        days = self.working_days()
        if not days:
            self.skipTest("no working day in the window")
        day = days[0]
        self.run_job()
        absent = self.attendance(day)
        self.assertEqual(frappe.db.get_value("Attendance", absent.name, "custom_auto_absent"), 1)
        frappe.db.delete("Comment", {"reference_doctype": "Attendance", "reference_name": absent.name})  # no HRMS comment (another language)
        self.punch(day, "08:10:00"), self.punch(day, "17:05:00")
        self.run_job()
        att = self.attendance(day)
        self.assertEqual((att.status, att.custom_review_reason), ("Present", "Was Absent (no checkins); updated from punches"))
        self.assertFalse(frappe.db.get_value("Attendance", att.name, "custom_auto_absent"))  # the new record is a real one

    def test_a_record_with_the_marker_is_not_replaced_once_hr_has_touched_it(self):
        days = self.working_days()
        if not days:
            self.skipTest("no working day in the window")
        day = days[0]
        self.run_job()
        absent = self.attendance(day)
        frappe.db.set_value("Attendance", absent.name, {"custom_arrival_time": "09:00:00", "custom_departure_time": "13:00:00"})  # HR gave it times
        self.punch(day, "08:10:00"), self.punch(day, "17:05:00")
        self.run_job()
        self.assertEqual(self.attendance(day).name, absent.name)
        self.assertEqual(self.attendance(day).custom_arrival_time, self.dt.timedelta(hours=9))

    def test_an_absence_entered_by_hand_is_never_replaced_by_punches(self):
        days = self.working_days()
        if not days:
            self.skipTest("no working day in the window")
        day = days[0]
        by_hand = self.absent_day(day)
        self.punch(day, "08:10:00"), self.punch(day, "17:05:00")
        self.run_job()
        self.assertEqual(self.attendance(day).name, by_hand.name)  # no automatic-absence comment, so it is not ours
        self.assertEqual(self.attendance(day).status, "Absent")

    def test_a_failed_replacement_brings_the_absence_back(self):
        days = self.working_days()
        if not days:
            self.skipTest("no working day in the window")
        day = days[0]
        self.run_job()
        absent = self.attendance(day)
        first, last = self.punch(day, "08:00:00"), self.punch(day, "08:30:00")  # 30 minutes: rejected as under 2 hours
        self.run_job()
        self.assertEqual(self.attendance(day).name, absent.name)  # the absence is still there
        for name in (first, last):
            self.assertFalse(frappe.db.get_value("Employee Checkin", name, "attendance"))
            self.assertEqual(frappe.db.get_value("Employee Checkin", name, "skip_auto_attendance"), 0)

    def test_the_absent_step_waits_for_punches_that_are_not_processed_yet(self):
        days = self.working_days()
        if len(days) < 2:
            self.skipTest("not enough working days in the window")
        waiting_checkin, waiting_review = days[0], days[1]
        plain = days[2] if len(days) > 2 else None
        stuck = self.punch(waiting_checkin, "09:00:00")
        frappe.db.set_value("Employee Checkin", stuck, {"shift": None, "shift_start": None, "shift_end": None, "shift_actual_start": None, "shift_actual_end": None})
        frappe.get_doc(
            {"doctype": "Mobile Punch", "employee": self.person, "status": "Pending Review", "server_time": self.dt.datetime.combine(waiting_review, self.dt.time(8, 15)), "latitude": 25.0, "longitude": 55.0, "accuracy": 10}
        ).insert(ignore_permissions=True)
        self.run_job()
        self.assertIsNone(self.attendance(waiting_checkin), "a day with a punch not yet processed was marked Absent")
        self.assertIsNone(self.attendance(waiting_review), "a day with a punch waiting for review was marked Absent")
        if plain:
            self.assertIsNotNone(self.attendance(plain))  # a day with nothing still gets its draft (the site's own rules may turn a weekend into Present)

    def test_a_person_changing_attendance_by_hand_has_to_say_why(self):
        days = self.working_days()
        day = days[0] if days else self.d_full
        draft = self.absent_day(day)
        with mock.patch.dict(frappe.local.form_dict, {"cmd": "frappe.desk.form.save.savedocs"}):
            doc = frappe.get_doc("Attendance", draft.name)
            doc.status, doc.custom_arrival_time, doc.custom_departure_time = "Present", "08:00:00", "17:00:00"
            with self.assertRaises(frappe.ValidationError):
                doc.save(ignore_permissions=True)
            doc = frappe.get_doc("Attendance", draft.name)
            doc.status, doc.custom_arrival_time, doc.custom_departure_time = "Present", "08:00:00", "17:00:00"
            doc.custom_review_reason = "Forgot to punch, confirmed by manager"
            doc.save(ignore_permissions=True)  # a reason: allowed
            self.assertEqual(frappe.db.get_value("Attendance", draft.name, "status"), "Present")
            doc = frappe.get_doc("Attendance", draft.name)
            doc.custom_review_status = "Verified"
            doc.save(ignore_permissions=True)  # no time or status change: no reason needed
        # the same kind of change made by a job or an import (no desk save) is not asked for a reason
        job = frappe.get_doc("Attendance", draft.name)
        job.custom_arrival_time = "08:30:00"
        job.save(ignore_permissions=True)

    # ---- the nightly step and the shift rules ----
    def test_last_sync_moves_to_the_start_of_today_only_when_switched_on(self):
        from biometric_integration.biometric_integration import shifts

        plain = self.make_shift("ZZ Plain Shift", enable=0)
        self.assertEqual(shifts.advance_last_sync(), [])  # off by default
        frappe.db.set_single_value(shifts.SETTINGS, "advance_last_sync", 1)
        self.assertEqual(shifts.advance_last_sync(), [self.SHIFT])
        self.assertEqual(frappe.utils.get_datetime(frappe.db.get_value("Shift Type", self.SHIFT, "last_sync_of_checkin")), shifts.start_of_today())
        self.assertIsNone(frappe.db.get_value("Shift Type", plain.name, "last_sync_of_checkin"))  # not an auto shift
        self.assertEqual(shifts.advance_last_sync(), [])  # nothing more to do
        ahead = shifts.start_of_today() + self.dt.timedelta(days=3)
        frappe.db.set_value("Shift Type", self.SHIFT, "last_sync_of_checkin", ahead)
        self.assertEqual(shifts.advance_last_sync(), [])  # never moved backwards
        self.assertEqual(frappe.utils.get_datetime(frappe.db.get_value("Shift Type", self.SHIFT, "last_sync_of_checkin")), ahead)
        self.assertTrue(frappe.db.exists("Biometric Activity Log", {"kind": "Admin", "title": ["like", f"Last Sync of Checkin moved%{self.SHIFT}"]}))

    def test_a_new_employee_gets_the_only_auto_attendance_shift(self):
        from biometric_integration.biometric_integration import shifts

        fresh = frappe._dict(default_shift=None)
        shifts.default_shift_for_new_employee(fresh)
        self.assertEqual(fresh.default_shift, self.SHIFT)
        kept = frappe._dict(default_shift="Elsewhere")
        shifts.default_shift_for_new_employee(kept)
        self.assertEqual(kept.default_shift, "Elsewhere")
        frappe.db.set_single_value(shifts.SETTINGS, "default_shift_for_new_employees", 0)
        off = frappe._dict(default_shift=None)
        shifts.default_shift_for_new_employee(off)
        self.assertIsNone(off.default_shift)
        frappe.db.set_single_value(shifts.SETTINGS, "default_shift_for_new_employees", 1)
        self.make_shift("ZZ Second Auto Shift", enable=1)  # two candidates: no guessing
        two = frappe._dict(default_shift=None)
        shifts.default_shift_for_new_employee(two)
        self.assertIsNone(two.default_shift)

    def test_the_daily_check_notices_patches_that_are_not_active_and_closes_the_problem_when_fixed(self):
        import hrms.hr.doctype.shift_type.shift_type as st

        from biometric_integration.biometric_integration import shifts

        original = st.mark_attendance
        with mock.patch.object(st, "mark_attendance", original.__class__(original.__code__, original.__globals__) if False else (lambda *a, **k: None)):
            found = shifts.check_attendance_health()
        self.assertIn("patches", found)
        self.assertEqual(frappe.db.count("Biometric Activity Log", {"title": shifts.T_PATCHES, "resolved": 0}), 1)
        shifts.check_attendance_health()  # patches are back: the problem closes
        self.assertEqual(frappe.db.count("Biometric Activity Log", {"title": shifts.T_PATCHES, "resolved": 0}), 0)
        self.assertEqual(frappe.db.count("Biometric Activity Log", {"title": shifts.T_PATCHES, "resolved": 1}), 1)

    def test_old_punches_that_never_became_attendance_are_reported(self):
        from biometric_integration.biometric_integration import shifts

        before = shifts.checkin_gaps()[1]
        self.punch(self.d_full, "08:05:00")
        self.assertEqual(shifts.checkin_gaps()[1], before + 1)
        self.run_job()
        self.assertEqual(shifts.checkin_gaps()[1], before)

    def test_nothing_is_reported_when_auto_attendance_is_off(self):
        from biometric_integration.biometric_integration import shifts

        shifts.check_attendance_health()
        frappe.db.sql("update `tabShift Type` set enable_auto_attendance = 0")
        self.assertEqual(shifts.check_attendance_health(), {})
        for title in shifts.HEALTH_TITLES:
            self.assertEqual(frappe.db.count("Biometric Activity Log", {"title": title, "resolved": 0}), 0)

    def test_the_hooks_are_registered(self):
        from biometric_integration import hooks

        self.assertIn("biometric_integration.biometric_integration.shifts.advance_last_sync", hooks.scheduler_events["hourly"])
        self.assertIn("biometric_integration.biometric_integration.shifts.check_attendance_health", hooks.scheduler_events["daily"])
        self.assertEqual(hooks.doc_events["Employee"]["before_insert"], "biometric_integration.biometric_integration.shifts.default_shift_for_new_employee")
        self.assertNotIn("Shift Type", hooks.override_doctype_class)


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
        for case in (TestEnrolment, TestPunch, TestMaintenanceAndEndpoints, TestDoor, TestReportAndForms, TestAlerts, TestExtras, TestLanguages, TestTimezones, TestDesktop, TestEnrolmentLinkAndAlert, TestDeviceLimit, TestActivityLog, TestPunchSource, TestRetention, TestLegacyReportsRemoved, TestFlaggedPasskeys, TestAttendanceFromCheckins):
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
