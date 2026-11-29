# Copyright (c) 2026, NDV and contributors
# For license information, please see license.txt

"""Pure helpers for mobile punches: distance, fence, flags. No Frappe imports."""

import math
from datetime import datetime

EARTH_RADIUS_M = 6371008.8
CLOCK_SKEW_SECONDS = 120
# Flags that send an otherwise good punch to review instead of accepting it.
BLOCKING_FLAGS = frozenset({"sign_count_regression", "impossible_travel", "shared_phone"})


def haversine_m(lat1, lon1, lat2, lon2):
    """Great-circle distance in metres."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dphi = p2 - p1
    dlmb = math.radians(lon2 - lon1)
    a = math.sin(dphi / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dlmb / 2) ** 2
    return 2 * EARTH_RADIUS_M * math.asin(min(1.0, math.sqrt(a)))


def parse_coordinates(lat, lng, accuracy):
    """Return (lat, lng, accuracy) as floats or raise ValueError for anything unusable."""
    try:
        lat, lng, accuracy = float(lat), float(lng), float(accuracy)
    except (TypeError, ValueError):
        raise ValueError("Location is missing or not a number")
    if any(math.isnan(v) or math.isinf(v) for v in (lat, lng, accuracy)):
        raise ValueError("Location is not a number")
    if not -90 <= lat <= 90 or not -180 <= lng <= 180:
        raise ValueError("Location is out of range")
    if accuracy < 0:
        raise ValueError("Accuracy is negative")
    return lat, lng, accuracy


def nearest_site(lat, lng, sites):
    """
    Pick the site for a fix. ``sites`` is a list of dicts with name, latitude, longitude, radius_m.
    Returns ``(site, distance_m)`` or ``(None, None)`` for an empty list. A site whose fence
    contains the point wins over a site that is nearer by centre but does not contain it.
    """
    best = None
    for site in sites:
        dist = haversine_m(lat, lng, site["latitude"], site["longitude"])
        key = (0 if dist <= site["radius_m"] else 1, dist)
        if best is None or key < best[0]:
            best = (key, site, dist)
    if best is None:
        return None, None
    return best[1], best[2]


def clock_skew_seconds(client_time, server_time):
    """Absolute difference in seconds, or None when the client time is missing/unparseable."""
    if not client_time:
        return None
    if isinstance(client_time, str):
        try:
            client_time = datetime.fromisoformat(client_time.replace("Z", "+00:00"))
        except ValueError:
            return None
    if client_time.tzinfo is not None:
        # convert an aware client time to the server's naive local time
        client_time = client_time.astimezone().replace(tzinfo=None)
    try:
        return abs((client_time - server_time).total_seconds())
    except TypeError:
        return None


def speed_kmh(prev, current):
    """
    Speed between two fixes, each ``(lat, lng, datetime)``. None when it cannot be computed
    (no previous fix, or no time passed).
    """
    if not prev or not current:
        return None
    seconds = (current[2] - prev[2]).total_seconds()
    if seconds <= 0:
        return None
    metres = haversine_m(prev[0], prev[1], current[0], current[1])
    return (metres / seconds) * 3.6


def collect_flags(
    *,
    first_use=False,
    skew_seconds=None,
    same_spot_as_last=False,
    travel_speed_kmh=None,
    max_speed_kmh=150,
    sign_count_regressed=False,
    shared_phone=False,
    desktop_browser=False,
):
    """Return the ordered list of flag names for a punch."""
    flags = []
    if first_use:
        flags.append("new_device")
    if skew_seconds is not None and skew_seconds > CLOCK_SKEW_SECONDS:
        flags.append("clock_skew")
    if same_spot_as_last:
        flags.append("repeated_coordinates")
    if travel_speed_kmh is not None and travel_speed_kmh > max_speed_kmh:
        flags.append("impossible_travel")
    if sign_count_regressed:
        flags.append("sign_count_regression")
    if shared_phone:
        flags.append("shared_phone")
    if desktop_browser:
        flags.append("desktop_browser")
    return flags


def has_blocking_flag(flags):
    return any(f in BLOCKING_FLAGS for f in flags)


def same_spot(a, b, places=5):
    """True when two (lat, lng) pairs are identical at ``places`` decimals (about 1 m)."""
    if not a or not b:
        return False
    return round(a[0], places) == round(b[0], places) and round(a[1], places) == round(b[1], places)


def decide_status(within_fence, out_of_fence_action, flags, extra_blocking=()):
    """Return "Accepted", "Pending Review" or "Rejected" (accuracy is handled by the caller)."""
    if not within_fence and out_of_fence_action == "Reject":
        return "Rejected"
    if not within_fence or has_blocking_flag(flags) or any(f in extra_blocking for f in flags):
        return "Pending Review"
    return "Accepted"


MOBILE_TOKENS = ("mobile", "android", "iphone", "ipad", "ipod", "windows phone", "opera mini")


def parse_device_hints(touch_points, ua_mobile):
    """Coerce what the phone's script sent into (int or None, bool or None)."""
    try:
        touch = int(touch_points) if touch_points not in (None, "", "null") else None
    except (TypeError, ValueError):
        touch = None
    if isinstance(ua_mobile, str):
        ua_mobile = {"true": True, "1": True, "false": False, "0": False}.get(ua_mobile.strip().lower())
    return touch, (ua_mobile if isinstance(ua_mobile, bool) else None)


def is_desktop_browser(user_agent, touch_points=None, ua_mobile=None):
    """
    True when the browser identifies itself as a laptop or desktop. An unknown browser is not guessed at.
    A Mac-looking browser that has a touch screen is an iPad asking for the desktop site, so it counts
    as a phone or tablet; a touch-screen Windows laptop does not, so touch alone is not trusted.
    The browser can lie about all of this: it raises the bar, it does not close the gap.
    """
    if ua_mobile is True:
        return False
    agent = (user_agent or "").lower()
    if not agent:
        return False
    if any(token in agent for token in MOBILE_TOKENS):
        return False
    if "macintosh" in agent and (touch_points or 0) >= 2:
        return False
    return True
