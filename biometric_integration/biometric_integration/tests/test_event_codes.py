# Copyright (c) 2026, NDV and contributors
# For license information, please see license.txt

"""Pure tests for the event code tables (no Frappe needed)."""

import unittest

from biometric_integration.biometric_integration.event_codes import (
    classify_access_event,
    classify_alarm_event,
    find_val,
    get_sub_type,
    parse_event_time,
)


class TestEventCodes(unittest.TestCase):
    def test_face_success_is_granted_not_denied(self):
        # 75 = Face Authentication Succeeded; it used to be in the denied set.
        ev = {"AccessControllerEvent": {"majorEventType": 5, "subEventType": 75, "employeeNoString": "12"}}
        access = classify_access_event(ev)
        self.assertFalse(access["is_denied"])
        self.assertEqual(access["status"], "Granted")
        self.assertEqual(access["method"], "Face Recognition")

    def test_face_failure_is_denied(self):
        ev = {"AccessControllerEvent": {"majorEventType": 5, "subEventType": 76}}
        self.assertTrue(classify_access_event(ev)["is_denied"])

    def test_description_keywords_still_deny(self):
        self.assertTrue(classify_access_event({"eventDescription": "Authentication Failed"})["is_denied"])
        self.assertTrue(classify_access_event({"eventDescription": "Access denied"})["is_denied"])

    def test_card_and_pin_methods(self):
        self.assertEqual(classify_access_event({"subEventType": 38})["method"], "Keyfob / Card")
        self.assertEqual(classify_access_event({"cardNo": "123"})["method"], "Keyfob / Card")
        self.assertEqual(classify_access_event({"subEventType": 15})["method"], "Keypad PIN")

    def test_alarm_by_code_and_by_keyword(self):
        self.assertEqual(classify_alarm_event({"subEventType": 67})[0], "Duress Alarm")
        self.assertEqual(classify_alarm_event({"AccessControllerEvent": {"subEventType": 72}})[0], "Tamper Alarm")
        self.assertEqual(classify_alarm_event({"eventDescription": "Door Held Open"})[0], "Door Held Open Alert")
        self.assertEqual(classify_alarm_event({"eventType": "Blacklist hit"})[0], "Blacklist Attempt")

    def test_normal_event_is_not_an_alarm(self):
        self.assertIsNone(classify_alarm_event({"subEventType": 75}))
        self.assertIsNone(classify_alarm_event("not a dict"))

    def test_sub_type_parsing(self):
        self.assertEqual(get_sub_type({"AccessControllerEvent": {"subEventType": "75"}}), 75)
        self.assertEqual(get_sub_type({"minor": 4}), 4)
        self.assertIsNone(get_sub_type({"subEventType": "abc"}))
        self.assertIsNone(get_sub_type({}))

    def test_find_val_and_time(self):
        self.assertEqual(find_val({"a": {"b": [{"employeeNo": "7"}]}}, ("employeeNo",)), "7")
        self.assertIsNone(find_val({"a": ""}, ("a",)))
        self.assertEqual(parse_event_time("2026-11-26T08:15:30+04:00").hour, 8)
        self.assertIsNone(parse_event_time("garbage"))


if __name__ == "__main__":
    unittest.main()
