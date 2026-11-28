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


if __name__ == "__main__":
    unittest.main()
