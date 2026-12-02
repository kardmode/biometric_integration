# Copyright (c) 2026, NDV and contributors
# For license information, please see license.txt

"""
Checks that need a real site. Every check is rolled back and commits are refused.

    cd ~/frappe-bench/sites
    ../env/bin/python -m biometric_integration.biometric_integration.tests.bench_checks mrp.localhost [-v]

Not named test_*.py on purpose: Frappe's own runner would create ERPNext _Test records.
"""

import argparse
import json
import os
import sys
import unittest

import frappe
from frappe.utils import add_to_date, now_datetime
from werkzeug.test import EnvironBuilder

from biometric_integration.biometric_integration import api, events
from biometric_integration.biometric_integration.checkin_utils import resolve_employee
from biometric_integration.biometric_integration.doctype.biometric_device.biometric_device import (
    check_remote_authorization,
)


def _refuse_commit(*args, **kwargs):
    raise AssertionError("a check tried to commit; checks must leave the site untouched")


def _fake_request(query="", headers=None, body=None):
    builder = EnvironBuilder(
        method="POST" if body is not None else "GET",
        query_string=query,
        headers=headers or {},
        json=body,
    )
    frappe.local.request = builder.get_request()
    frappe.local.response = frappe._dict()


class BenchCase(unittest.TestCase):
    def setUp(self):
        frappe.set_user("Administrator")
        self.emps = frappe.get_all(
            "Employee",
            filters={"status": "Active", "custom_biometric_exempt": ["!=", 1]},
            fields=["name", "employee_name"],
            limit=4,
            order_by="name asc",
        )
        self.assertGreaterEqual(len(self.emps), 3, "site needs 3 active employees")
        # Any device ID used here must not collide with real data
        for e in self.emps:
            frappe.db.set_value("Employee", e.name, "attendance_device_id", None, update_modified=False)

    def tearDown(self):
        frappe.set_user("Administrator")
        frappe.db.rollback()

    def make_device(self, name, **kw):
        doc = frappe.get_doc({
            "doctype": "Biometric Device",
            "device_name": name,
            "username": "zz",  # mandatory; with no IP, before_save makes no network call
            "password": "zz",
            "enabled": 1,
            "enable_attendance": 1,
            "enable_access_control": 1,
            "allow_all_active_employees": 1,
            "device_direction": "IN",
            "punch_cooldown_minutes": 5,
            **kw,
        })
        doc.insert(ignore_permissions=True)
        return doc

    def ev(self, emp_no, when, sub=75, serial=1, **extra):
        e = {"AccessControllerEvent": {
            "majorEventType": 5, "subEventType": sub, "employeeNoString": str(emp_no),
            "serialNo": serial, "dateTime": when,
        }}
        e["AccessControllerEvent"].update(extra)
        return e


class TestEmployeeResolution(BenchCase):
    def test_numeric_suffix_does_not_match_by_ending_digits(self):
        # The old `name LIKE '%1'` let device ID "1" match an employee ending in ...11.
        target = None
        for e in self.emps:
            tail = e.name.rsplit("-", 1)[-1].lstrip("0")
            if len(tail) >= 2:
                target, wrong = e, tail[-1]
                break
        if not target:
            self.skipTest("no employee ID with a 2+ digit numeric tail")
        emp, _ = resolve_employee(wrong)
        self.assertTrue(emp is None or emp["name"] != target.name)

    def test_zero_padded_variants_are_ambiguous_not_guessed(self):
        # attendance_device_id is unique, but '07' and '7' are different values that both
        # normalise to 7, so a scan of '007' cannot be told apart.
        a, b = self.emps[0], self.emps[1]
        frappe.db.set_value("Employee", a.name, "attendance_device_id", "07", update_modified=False)
        frappe.db.set_value("Employee", b.name, "attendance_device_id", "7", update_modified=False)
        emp, reason = resolve_employee("007")
        self.assertIsNone(emp)
        self.assertEqual(reason, "ambiguous")
        # an exact match still wins outright
        self.assertEqual(resolve_employee("7")[0]["name"], b.name)

    def test_reused_id_prefers_the_single_active_employee(self):
        a, b = self.emps[0], self.emps[1]
        frappe.db.set_value("Employee", a.name, "attendance_device_id", "08", update_modified=False)
        frappe.db.set_value("Employee", b.name, {"attendance_device_id": "8", "status": "Left"}, update_modified=False)
        emp, reason = resolve_employee("008", active_only=False)
        self.assertEqual(emp["name"], a.name)
        self.assertIsNone(reason)

    def test_strict_never_matches_on_employee_id(self):
        emp, reason = resolve_employee(self.emps[0].name, strict=True)
        self.assertIsNone(emp)
        self.assertEqual(reason, "not_found")
        emp, _ = resolve_employee(self.emps[0].name)
        self.assertEqual(emp["name"], self.emps[0].name)

    def test_leading_zeros_normalised(self):
        frappe.db.set_value("Employee", self.emps[0].name, "attendance_device_id", "0042", update_modified=False)
        self.assertEqual(resolve_employee("42", strict=True)[0]["name"], self.emps[0].name)
        self.assertEqual(resolve_employee("0042", strict=True)[0]["name"], self.emps[0].name)


class TestEventPipeline(BenchCase):
    def setUp(self):
        super().setUp()
        self.dev = self.make_device("ZZ Test Door A")
        self.emp = self.emps[0]
        frappe.db.set_value("Employee", self.emp.name, "attendance_device_id", "ZZ901", update_modified=False)
        self.t0 = add_to_date(now_datetime(), days=-2).strftime("%Y-%m-%dT%H:%M:%S")
        self.t1 = add_to_date(now_datetime(), days=-2, minutes=2).strftime("%Y-%m-%dT%H:%M:%S")
        self.dev_row = frappe.db.get_value("Biometric Device", self.dev.name, events.DEVICE_FIELDS, as_dict=True)

    def _run(self, ev):
        name = events.store_event(self.dev_row, ev)
        self.assertTrue(name)
        events.process_event(name)
        return frappe.db.get_value("Biometric Event Log", name, ["status", "result", "employee"], as_dict=True)

    def test_same_event_is_stored_once(self):
        ev = self.ev("ZZ901", self.t0, serial=500)
        self.assertTrue(events.store_event(self.dev_row, ev))
        self.assertIsNone(events.store_event(self.dev_row, ev))
        self.assertTrue(events.store_event(self.dev_row, self.ev("ZZ901", self.t0, serial=501)))

    def test_face_success_creates_checkin_and_granted_log(self):
        res = self._run(self.ev("ZZ901", self.t0, sub=75, serial=1))
        self.assertEqual(res.status, "Processed", res)
        self.assertEqual(res.employee, self.emp.name)
        self.assertTrue(frappe.db.exists("Employee Checkin", {"employee": self.emp.name, "device_id": "ZZ Test Door A", "custom_punch_source": "Biometric Device"}))
        self.assertTrue(frappe.db.exists("Door Access Log", {"device": self.dev.name, "status": "Granted", "employee": self.emp.name}))

    def test_second_punch_inside_cooldown_is_duplicate(self):
        self._run(self.ev("ZZ901", self.t0, serial=1))
        events_before = frappe.db.count("Employee Checkin", {"employee": self.emp.name})
        dev2 = self.make_device("ZZ Test Door B", enable_access_control=0)
        row = frappe.db.get_value("Biometric Device", dev2.name, events.DEVICE_FIELDS, as_dict=True)
        name = events.store_event(row, self.ev("ZZ901", self.t1, serial=2))
        events.process_event(name)
        res = frappe.db.get_value("Biometric Event Log", name, ["status", "result"], as_dict=True)
        self.assertEqual(res.status, "Duplicate", res)
        self.assertEqual(frappe.db.count("Employee Checkin", {"employee": self.emp.name}), events_before)

    def test_denied_event_logs_denied_and_no_checkin(self):
        res = self._run(self.ev("ZZ901", self.t0, sub=76, serial=3))
        self.assertEqual(res.status, "Processed")
        self.assertFalse(frappe.db.exists("Employee Checkin", {"employee": self.emp.name, "device_id": "ZZ Test Door A"}))
        self.assertTrue(frappe.db.exists("Door Access Log", {"device": self.dev.name, "status": "Denied"}))

    def test_unknown_employee_is_skipped_with_a_reason(self):
        dev2 = self.make_device("ZZ Test Door C", enable_access_control=0)
        row = frappe.db.get_value("Biometric Device", dev2.name, events.DEVICE_FIELDS, as_dict=True)
        name = events.store_event(row, self.ev("NOBODY-1", self.t0, serial=4))
        events.process_event(name)
        res = frappe.db.get_value("Biometric Event Log", name, ["status", "result"], as_dict=True)
        self.assertEqual(res.status, "Skipped", res)
        self.assertIn("Unknown employee", res.result)

    def test_alarm_writes_door_log(self):
        res = self._run(self.ev("ZZ901", self.t0, sub=67, serial=5))
        self.assertEqual(res.status, "Processed")
        self.assertTrue(frappe.db.exists("Door Access Log", {"device": self.dev.name, "status": "Duress Alarm"}))

    def test_failed_processing_marks_error_and_retries(self):
        ev = self.ev("ZZ901", self.t0, serial=6)
        name = events.store_event(self.dev_row, ev)
        frappe.db.set_value("Biometric Event Log", name, "raw_event", "{not json", update_modified=False)
        events.process_event(name)
        row = frappe.db.get_value("Biometric Event Log", name, ["status", "retry_count"], as_dict=True)
        self.assertEqual((row.status, row.retry_count), ("Error", 1))
        # repaired payload processes on the next retry
        frappe.db.set_value("Biometric Event Log", name, "raw_event", json.dumps(ev), update_modified=False)
        events.process_event(name)
        self.assertEqual(frappe.db.get_value("Biometric Event Log", name, "status"), "Processed")


class TestEndpointAuth(BenchCase):
    def setUp(self):
        super().setUp()
        self.dev = self.make_device("ZZ Test Gate")
        self.emp = self.emps[0]
        frappe.db.set_value("Employee", self.emp.name, "attendance_device_id", "ZZ902", update_modified=False)
        self.token = self.dev.webhook_secret_key
        self.assertTrue(self.token)

    def test_push_receiver_stores_each_event_once(self):
        when = add_to_date(now_datetime(), days=-2).strftime("%Y-%m-%dT%H:%M:%S")
        body = self.ev("ZZ902", when, serial=900)

        _fake_request("token=wrong", body=body)
        api.hikvision_event_receiver()
        self.assertEqual(frappe.local.response.http_status_code, 401)

        frappe.db.set_value("Biometric Device", self.dev.name, "status", "Offline", update_modified=False)
        _fake_request(f"token={self.token}", body=body)
        res = api.hikvision_event_receiver()
        self.assertEqual((res["processed"], res["duplicates"]), (1, 0), res)
        self.assertEqual(frappe.db.count("Biometric Event Log", {"device": self.dev.name}), 1)
        self.assertEqual(frappe.db.get_value("Biometric Device", self.dev.name, "status"), "Online")

        _fake_request(f"token={self.token}", body=body)  # the terminal re-sends it
        res = api.hikvision_event_receiver()
        self.assertEqual((res["processed"], res["duplicates"]), (0, 1), res)
        self.assertEqual(frappe.db.count("Biometric Event Log", {"device": self.dev.name}), 1)

    def test_token_lookup_is_exact(self):
        self.assertEqual(events.get_device_by_token(self.token)["name"], self.dev.name)
        self.assertIsNone(events.get_device_by_token(self.token.upper()))
        self.assertIsNone(events.get_device_by_token("wrong"))
        self.assertIsNone(events.get_device_by_token(None))

    def test_door_sensor_needs_token(self):
        _fake_request("device=ZZ Test Gate&state=open")
        res = api.door_sensor_webhook()
        self.assertEqual(res["status"], "error")
        self.assertEqual(frappe.local.response.http_status_code, 401)
        self.assertFalse(frappe.db.exists("Door Access Log", {"device": self.dev.name, "status": "Door Opened"}))

        _fake_request(f"state=open&token={self.token}")
        res = api.door_sensor_webhook()
        self.assertEqual(res["status"], "success")
        self.assertTrue(frappe.db.exists("Door Access Log", {"device": self.dev.name, "status": "Door Opened"}))

    def test_token_cannot_be_used_for_another_device(self):
        _fake_request(f"device=Some Other Door&state=open&token={self.token}")
        res = api.door_sensor_webhook()
        self.assertEqual(res["status"], "error")
        self.assertEqual(frappe.local.response.http_status_code, 403)

    def test_token_in_header_works(self):
        _fake_request("state=closed", headers={"X-Webhook-Token": self.token})
        self.assertEqual(api.door_sensor_webhook()["status"], "success")

    def test_card_verify_requires_token_then_authorises(self):
        _fake_request("card_id=ZZ902")
        self.assertFalse(api.verify_card_access()["authorized"])
        self.assertEqual(frappe.local.response.http_status_code, 401)

        _fake_request(f"card_id=ZZ902&token={self.token}")
        res = api.verify_card_access()
        self.assertTrue(res["authorized"], res)  # used to be always denied (dict had no status)
        self.assertEqual(res["employee_name"], self.emp.employee_name)

        _fake_request(f"card_id=NOPE&token={self.token}")
        self.assertFalse(api.verify_card_access()["authorized"])

    def test_card_verify_never_matches_employee_id(self):
        _fake_request(f"card_id={self.emp.name}&token={self.token}")
        self.assertFalse(api.verify_card_access()["authorized"])

    def test_card_verify_respects_door_roles(self):
        frappe.db.set_value("Biometric Device", self.dev.name, "allow_all_active_employees", 0, update_modified=False)
        doc = frappe.get_doc("Biometric Device", self.dev.name)
        doc.append("allowed_employees", {"employee": self.emps[1].name})
        doc.save(ignore_permissions=True)
        _fake_request(f"card_id=ZZ902&token={self.token}")
        res = api.verify_card_access()
        self.assertFalse(res["authorized"])


class TestAccessibleDoors(BenchCase):
    def test_bulk_matches_per_device_check_and_query_count_is_flat(self):
        devs = [self.make_device(f"ZZ Bulk {i}") for i in range(3)]
        users = frappe.get_all("User", filters={"enabled": 1, "name": ["not in", ["Guest"]]}, pluck="name", limit=6)
        role = frappe.db.get_value("Has Role", {"parenttype": "User", "role": ["not in", ["System Manager", "All", "Guest"]]}, "role")
        if role:
            d = frappe.get_doc("Biometric Device", devs[0].name)
            d.append("remote_allowed_roles", {"role": role})
            d.save(ignore_permissions=True)
        for u in users:
            frappe.set_user(u)
            expected = set()
            for name in frappe.get_all("Biometric Device", filters={"enabled": 1, "enable_access_control": 1}, pluck="name"):
                if frappe.get_doc("Biometric Device", name).is_remote_user_authorized(u):
                    expected.add(name)
            got = {d["name"] for d in api.get_accessible_doors()}
            self.assertEqual(got, expected, u)
        frappe.set_user("Administrator")

        # measure as an ordinary user so the child-table queries are included
        plain = next((u for u in users if "System Manager" not in frappe.get_roles(u) and u != "Administrator"), None)
        if plain:
            frappe.set_user(plain)
        api.get_accessible_doors()  # warm the per-request role cache

        def count_queries():
            n = [0]
            real = frappe.db.sql

            def counting(*a, **k):
                n[0] += 1
                return real(*a, **k)

            frappe.db.sql = counting
            try:
                api.get_accessible_doors()
            finally:
                frappe.db.sql = real
            return n[0]

        with_three = count_queries()
        for i in range(3, 9):
            self.make_device(f"ZZ Bulk {i}")
        self.assertEqual(count_queries(), with_three, "query count must not grow with the number of doors")

    def test_shift_rules_unchanged(self):
        self.assertTrue(check_remote_authorization("Administrator", set(), [], []))
        self.assertTrue(check_remote_authorization("x@y", {"System Manager"}, [], []))
        self.assertFalse(check_remote_authorization("x@y", {"Guard"}, [], []))
        self.assertTrue(check_remote_authorization("x@y", {"Guard"}, [], [("Guard", None)]))
        ok, reason = check_remote_authorization("x@y", set(), [], [], return_reason=True)
        self.assertFalse(ok)
        self.assertIn("not authorized", reason)


class TestSchedule(unittest.TestCase):
    def test_daily_pull_runs_every_day_and_retry_jobs_registered(self):
        from biometric_integration import hooks

        cron = hooks.scheduler_events["cron"]
        self.assertIn("15 8 * * *", cron)
        self.assertFalse([k for k in cron if k.split()[4] != "*"], "no weekday exclusions")
        self.assertIn("biometric_integration.biometric_integration.events.retry_pending_events", hooks.scheduler_events["hourly"])
        self.assertIn("biometric_integration.biometric_integration.events.purge_old_events", hooks.scheduler_events["daily"])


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
        loader = unittest.defaultTestLoader
        suite = unittest.TestSuite()
        for case in (TestEmployeeResolution, TestEventPipeline, TestEndpointAuth, TestAccessibleDoors, TestSchedule):
            for t in loader.loadTestsFromTestCase(case):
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
