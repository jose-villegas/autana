"""Host side of the TIME verb: the host timezone as a POSIX TZ, the SET line, and the reply parser."""

import ctypes
import os
from pathlib import Path
import re
import sys
import time
import zoneinfo

from console_protocol import REPO, read_define

REPLY_HEADER = REPO / "launcher/main/clock/console/console_time_reply.h"
TIME_VERB = read_define(REPLY_HEADER, "CONSOLE_TIME_VERB")
TIME_SET = read_define(REPLY_HEADER, "CONSOLE_TIME_SET_WORD")
TIME_QUICK = read_define(REPLY_HEADER, "CONSOLE_TIME_QUICK_WORD")
TIME_USAGE_REPLY = f"{TIME_VERB} error {read_define(REPLY_HEADER, 'CONSOLE_TIME_USAGE')}"
TIME_UNSET = read_define(REPLY_HEADER, "CONSOLE_TIME_UNSET")
CLOCK_HEADER = REPO / "launcher/main/clock/clock_decode.h"
TZ_MAX = read_define(CLOCK_HEADER, "CLOCK_TZ_MAX")
MAX_TRANSITION_HOUR = read_define(CLOCK_HEADER, "CLOCK_TZ_TRANSITION_HOUR_MAX")
UNITS_HEADER = REPO / "launcher/packages/math/include/math/scalar/units.h"
MILLISECONDS_PER_SECOND = read_define(UNITS_HEADER, "MATH_MS_PER_S")
NANOSECONDS_PER_MILLISECOND = (read_define(UNITS_HEADER, "MATH_NS_PER_US") *
                               read_define(UNITS_HEADER, "MATH_US_PER_MS"))
NANOSECONDS_PER_SECOND = NANOSECONDS_PER_MILLISECOND * MILLISECONDS_PER_SECOND
SECONDS_PER_MINUTE = read_define(UNITS_HEADER, "MATH_S_PER_MIN")
MINUTES_PER_HOUR = read_define(UNITS_HEADER, "MATH_MIN_PER_HOUR")
HOURS_PER_DAY = read_define(UNITS_HEADER, "MATH_HOURS_PER_DAY")
WIN_TZ_INVALID = 0xffffffff

_TIME_ERROR_REPLY = re.compile(rf"{TIME_VERB} error [a-z]+", re.ASCII)
_TIME_REPLY = re.compile(
    rf"{TIME_VERB} utc=(\d+|{TIME_UNSET}) tz=([\x21-\x7e]{{1,{TZ_MAX}}}) "
    rf"local=(\d{{4}}-\d\d-\d\dT\d\d:\d\d:\d\d|{TIME_UNSET}) "
    rf"rtc=(\d+|{TIME_UNSET}) drift_ms=(-?\d+) synced_s=(\d+)", re.ASCII)


class SystemTime(ctypes.Structure):
    _fields_ = [(name, ctypes.c_uint16) for name in (
        "year", "month", "weekday", "day", "hour", "minute", "second", "millisecond")]


class DynamicTimeZoneInformation(ctypes.Structure):
    _fields_ = [
        ("bias", ctypes.c_int32),
        ("standard_name", ctypes.c_uint16 * 32),
        ("standard_date", SystemTime),
        ("standard_bias", ctypes.c_int32),
        ("daylight_name", ctypes.c_uint16 * 32),
        ("daylight_date", SystemTime),
        ("daylight_bias", ctypes.c_int32),
        ("key_name", ctypes.c_uint16 * 128),
        ("dynamic_disabled", ctypes.c_ubyte),
    ]


def tzif_footer(data):
    """Extract the POSIX footer of a TZif v2 or newer file."""
    if data[:5] not in (b"TZif2", b"TZif3", b"TZif4"):
        raise ValueError("timezone file needs a TZif v2 or newer footer")
    parts = data.rsplit(b"\n", 2)
    if len(parts) != 3 or parts[2] or not parts[1]:
        raise ValueError("timezone file has no POSIX TZ footer")
    try:
        rule = parts[1].decode("ascii")
    except UnicodeDecodeError as error:
        raise ValueError("timezone file has a non-ASCII POSIX TZ footer") from error
    return rule


def _zone_file(zone):
    if not zone:
        return Path("/etc/localtime")
    file = Path(zone.removeprefix(":"))
    if ".." not in file.parts:
        if file.is_absolute():
            return file
        tzdir = os.environ.get("TZDIR")
        for directory in (tzdir,) if tzdir else zoneinfo.TZPATH:
            candidate = Path(directory) / file
            if candidate.is_file():
                return candidate
    return None


def _numeric_zone(bias):
    hours, minutes = divmod(abs(bias), MINUTES_PER_HOUR)
    name_sign = "-" if bias > 0 else "+"
    offset_sign = "-" if bias < 0 else ""
    name_minutes = f"{minutes:02d}" if minutes else ""
    offset_minutes = f":{minutes:02d}" if minutes else ""
    return f"<{name_sign}{hours:02d}{name_minutes}>", f"{offset_sign}{hours}{offset_minutes}"


def _windows_transition(date):
    if date.year:
        raise ValueError("Windows timezone uses an absolute transition date")
    if (date.hour, date.minute, date.second, date.millisecond) == (
            HOURS_PER_DAY - 1, MINUTES_PER_HOUR - 1, SECONDS_PER_MINUTE - 1, MILLISECONDS_PER_SECOND - 1):
        return f"M{date.month}.{date.day}.{date.weekday}/{HOURS_PER_DAY}"
    if date.millisecond:
        raise ValueError("Windows timezone uses a fractional-second transition")
    clock = str(date.hour)
    if date.minute or date.second:
        clock += f":{date.minute:02d}"
    if date.second:
        clock += f":{date.second:02d}"
    return f"M{date.month}.{date.day}.{date.weekday}/{clock}"


def windows_posix_tz(info):
    """Convert Windows bias minutes and recurring local transition times to POSIX TZ."""
    standard_bias = info.bias + info.standard_bias
    standard = "".join(_numeric_zone(standard_bias))
    if info.dynamic_disabled or not (info.standard_date.month or info.daylight_date.month):
        return standard
    if not (info.standard_date.month and info.daylight_date.month):
        raise ValueError("Windows timezone has an incomplete transition rule")
    daylight_bias = info.bias + info.daylight_bias
    name, offset = _numeric_zone(daylight_bias)
    if standard_bias - daylight_bias == MINUTES_PER_HOUR:
        offset = ""
    return f"{standard}{name}{offset},{_windows_transition(info.daylight_date)},{_windows_transition(info.standard_date)}"


def host_posix_tz():
    """Return the host timezone name and its POSIX rule within the firmware wire limit."""
    if sys.platform == "win32":
        info = DynamicTimeZoneInformation()
        read = ctypes.WinDLL("kernel32", use_last_error=True).GetDynamicTimeZoneInformation
        read.argtypes = [ctypes.POINTER(DynamicTimeZoneInformation)]
        read.restype = ctypes.c_uint32
        result = read(ctypes.byref(info))
        if result == WIN_TZ_INVALID:
            raise ctypes.WinError(ctypes.get_last_error())
        rule = windows_posix_tz(info)
        name = bytes(info.key_name).decode("utf-16-le").partition("\0")[0] or rule
    elif sys.platform.startswith("linux"):
        zone = os.environ.get("TZ")
        path = _zone_file(zone) if zone != "" else None
        name = zone or (str(path.resolve()) if path else "UTC0")
        if path:
            try:
                rule = tzif_footer(path.read_bytes())
            except (OSError, ValueError) as error:
                raise ValueError(f"{name}: {error}") from error
        elif zone.startswith(":") or "/" in zone.partition(",")[0]:
            raise ValueError(f"cannot find zoneinfo for TZ={zone!r}")
        else:
            rule = zone or "UTC0"
    else:
        raise ValueError(f"host timezone discovery is unavailable on {sys.platform}")
    if len(rule) > TZ_MAX:
        raise ValueError(f"host POSIX TZ exceeds the board's {TZ_MAX}-character limit")
    return name, rule


def time_set_line(tz):
    """Wait for the next host second, then return the TIME SET line stamped with it."""
    if not tz.isascii() or not tz.isprintable():
        raise ValueError("timezone must fit a printable ASCII console line")
    now = time.time_ns()
    time.sleep((NANOSECONDS_PER_SECOND - now % NANOSECONDS_PER_SECOND) / NANOSECONDS_PER_SECOND)
    return f"{TIME_VERB} {TIME_SET} {time.time_ns() // NANOSECONDS_PER_SECOND} {tz}"


def parse_time_reply(reply, *, zone=None):
    """Read a TIME reply, with unset UTC, local and RTC fields mapped to None."""
    match = _TIME_REPLY.fullmatch(reply)
    if not match:
        if zone and reply == TIME_USAGE_REPLY:
            raise ValueError(f"{zone}: {reply}")
        if _TIME_ERROR_REPLY.fullmatch(reply):
            raise ValueError(reply)
        raise ValueError("invalid TIME reply")
    utc, tz, local, rtc, drift, synced = match.groups()
    return dict(utc=None if utc == TIME_UNSET else int(utc), tz=tz, local=None if local == TIME_UNSET else local,
                rtc=None if rtc == TIME_UNSET else int(rtc), drift_ms=int(drift), synced_s=int(synced))
