# Copyright (c) 2026, NDV and contributors
# For license information, please see license.txt

"""Pure tests for mobile punch geometry and flag rules (no Frappe needed)."""

import unittest
from datetime import datetime, timedelta

from biometric_integration.biometric_integration.mobile import geo

DUBAI = (25.2048, 55.2708)


class TestGeo(unittest.TestCase):
    def test_haversine_known_distances(self):
        self.assertAlmostEqual(geo.haversine_m(*DUBAI, *DUBAI), 0, places=3)
        # 0.001 degree of latitude is about 111 m
        self.assertAlmostEqual(geo.haversine_m(25.0, 55.0, 25.001, 55.0), 111.2, delta=1)
        # Dubai to Abu Dhabi is roughly 125 km
        self.assertAlmostEqual(geo.haversine_m(25.2048, 55.2708, 24.4539, 54.3773) / 1000, 125, delta=10)

    def test_parse_coordinates(self):
        self.assertEqual(geo.parse_coordinates("25.2", "55.3", "12"), (25.2, 55.3, 12.0))
        for bad in [(None, 1, 1), ("x", 1, 1), (91, 0, 5), (0, 181, 5), (0, 0, -1), (float("nan"), 0, 5)]:
            with self.assertRaises(ValueError):
                geo.parse_coordinates(*bad)

    def test_nearest_site_prefers_the_fence_that_contains_the_point(self):
        near = {"name": "A", "latitude": 25.2000, "longitude": 55.27, "radius_m": 20}
        wide = {"name": "B", "latitude": 25.2010, "longitude": 55.27, "radius_m": 500}
        # 22 m from A (outside its 20 m radius), 89 m from B (inside)
        site, _dist = geo.nearest_site(25.2002, 55.27, [near, wide])
        self.assertEqual(site["name"], "B")
        site, _dist = geo.nearest_site(25.2000, 55.27, [near, wide])
        self.assertEqual(site["name"], "A")
        self.assertEqual(geo.nearest_site(0, 0, []), (None, None))

    def test_clock_skew(self):
        now = datetime(2026, 11, 27, 9, 0, 0)
        self.assertEqual(geo.clock_skew_seconds(now + timedelta(seconds=30), now), 30)
        self.assertEqual(geo.clock_skew_seconds("2026-11-27T09:10:00", now), 600)
        self.assertIsNone(geo.clock_skew_seconds(None, now))
        self.assertIsNone(geo.clock_skew_seconds("garbage", now))

    def test_speed(self):
        t = datetime(2026, 11, 27, 9, 0, 0)
        a = (25.0, 55.0, t)
        b = (25.0, 55.1, t + timedelta(hours=1))  # about 10 km in an hour
        self.assertAlmostEqual(geo.speed_kmh(a, b), 10.0, delta=0.5)
        self.assertIsNone(geo.speed_kmh(None, b))
        self.assertIsNone(geo.speed_kmh(a, (25.0, 55.1, t)))

    def test_flags_and_blocking(self):
        flags = geo.collect_flags(first_use=True, skew_seconds=500, same_spot_as_last=True)
        self.assertEqual(flags, ["new_device", "clock_skew", "repeated_coordinates"])
        self.assertFalse(geo.has_blocking_flag(flags))
        flags = geo.collect_flags(travel_speed_kmh=400, sign_count_regressed=True)
        self.assertEqual(flags, ["impossible_travel", "sign_count_regression"])
        self.assertTrue(geo.has_blocking_flag(flags))
        self.assertEqual(geo.collect_flags(skew_seconds=119, travel_speed_kmh=150), [])

    def test_same_spot(self):
        self.assertTrue(geo.same_spot((25.123456, 55.1), (25.123458, 55.1)))
        self.assertFalse(geo.same_spot((25.12345, 55.1), (25.12355, 55.1)))
        self.assertFalse(geo.same_spot(None, (1, 1)))

    def test_decide_status(self):
        self.assertEqual(geo.decide_status(True, "Review", []), "Accepted")
        self.assertEqual(geo.decide_status(True, "Review", ["new_device"]), "Accepted")
        self.assertEqual(geo.decide_status(True, "Review", ["impossible_travel"]), "Pending Review")
        self.assertEqual(geo.decide_status(False, "Review", []), "Pending Review")
        self.assertEqual(geo.decide_status(False, "Reject", []), "Rejected")


class TestDesktopDetection(unittest.TestCase):
    IPHONE = "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
    ANDROID = "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Mobile Safari/537.36"
    ANDROID_TABLET = "Mozilla/5.0 (Linux; Android 13; SM-X700) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"
    WINDOWS = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"
    MAC = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Safari/605.1.15"
    LINUX = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"

    def test_phones_and_tablets_are_not_desktops(self):
        for agent in (self.IPHONE, self.ANDROID, self.ANDROID_TABLET):
            self.assertFalse(geo.is_desktop_browser(agent), agent)

    def test_computers_are_desktops(self):
        for agent in (self.WINDOWS, self.MAC, self.LINUX):
            self.assertTrue(geo.is_desktop_browser(agent), agent)

    def test_unknown_browser_is_not_guessed_at(self):
        self.assertFalse(geo.is_desktop_browser(None))
        self.assertFalse(geo.is_desktop_browser(""))

    def test_an_ipad_asking_for_the_desktop_site_is_a_tablet_but_a_touch_laptop_is_still_a_computer(self):
        self.assertFalse(geo.is_desktop_browser(self.MAC, touch_points=5))
        self.assertTrue(geo.is_desktop_browser(self.MAC, touch_points=0))
        self.assertTrue(geo.is_desktop_browser(self.WINDOWS, touch_points=10))  # touch-screen Windows laptop

    def test_the_browsers_own_mobile_hint_wins(self):
        self.assertFalse(geo.is_desktop_browser(self.WINDOWS, ua_mobile=True))
        self.assertTrue(geo.is_desktop_browser(self.WINDOWS, ua_mobile=False))

    def test_hints_are_coerced_safely(self):
        self.assertEqual(geo.parse_device_hints("5", "true"), (5, True))
        self.assertEqual(geo.parse_device_hints(None, None), (None, None))
        self.assertEqual(geo.parse_device_hints("x", "maybe"), (None, None))
        self.assertEqual(geo.parse_device_hints(0, False), (0, False))

    def test_the_flag_is_recorded_and_only_blocks_when_asked(self):
        self.assertIn("desktop_browser", geo.collect_flags(desktop_browser=True))
        flags = ["desktop_browser"]
        self.assertEqual(geo.decide_status(True, "Review", flags), "Accepted")
        self.assertEqual(geo.decide_status(True, "Review", flags, extra_blocking=("desktop_browser",)), "Pending Review")
        self.assertEqual(geo.decide_status(True, "Review", [], extra_blocking=("desktop_browser",)), "Accepted")


if __name__ == "__main__":
    unittest.main()
