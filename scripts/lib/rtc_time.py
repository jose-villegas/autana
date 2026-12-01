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
TIME_UNSET = read_define(REPLY_HEADER, "CONSOLE_TIME_UNSET")
CLOCK_HEADER = REPO / "launcher/main/clock/clock_decode.h"
TZ_MAX = read_define(CLOCK_HEADER, "CLOCK_TZ_MAX")
TZ_LIBC_NAME_MAX = read_define(CLOCK_HEADER, "CLOCK_TZ_LIBC_NAME_MAX")
NANOSECONDS_PER_SECOND = 10**9
NANOSECONDS_PER_MILLISECOND = 10**6
MILLISECONDS_PER_SECOND = NANOSECONDS_PER_SECOND // NANOSECONDS_PER_MILLISECOND
MINUTES_PER_HOUR = 60
HOURS_PER_DAY = 24
LAST_MILLISECOND = 999
MAX_TRANSITION_HOUR = 167
WIN_TZ_INVALID = 0xffffffff

_NAME = rf"(?:[A-Za-z]{{3,{TZ_LIBC_NAME_MAX}}}|<[A-Za-z0-9+-]+>)"
_OFFSET = r"[+-]?\d{1,3}(?::\d{2}(?::\d{2})?)?"
_RULE = rf"(?:M\d+\.\d+\.\d+|J?\d+)(?:/{_OFFSET})?"
_POSIX_TZ = re.compile(rf"{_NAME}{_OFFSET}(?:{_NAME}(?:{_OFFSET})?(?:,{_RULE},{_RULE})?)?", re.ASCII)
_TRANSITION_TIME = re.compile(rf"/({_OFFSET})", re.ASCII)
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
    if not _POSIX_TZ.fullmatch(rule):
        raise ValueError("timezone file has an invalid POSIX TZ footer")
    _check_transition_times(rule)
    return rule


def _check_transition_times(rule):
    for clock in _TRANSITION_TIME.findall(rule):
        hour, minute, second = (clock.split(":") + ["0", "0"])[:3]
        if (clock.startswith("-") or int(hour) > MAX_TRANSITION_HOUR or
                int(minute) >= MINUTES_PER_HOUR or int(second) >= MINUTES_PER_HOUR):
            raise ValueError(f"POSIX TZ transition time {clock!r} is outside 0..{MAX_TRANSITION_HOUR} hours")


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
    raise ValueError(f"cannot find zoneinfo for TZ={zone!r}")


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
            HOURS_PER_DAY - 1, MINUTES_PER_HOUR - 1, MINUTES_PER_HOUR - 1, LAST_MILLISECOND):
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
    """Read the running OS's timezone and check the firmware's wire limit."""
    if sys.platform == "win32":
        info = DynamicTimeZoneInformation()
        read = ctypes.WinDLL("kernel32", use_last_error=True).GetDynamicTimeZoneInformation
        read.argtypes = [ctypes.POINTER(DynamicTimeZoneInformation)]
        read.restype = ctypes.c_uint32
        result = read(ctypes.byref(info))
        if result == WIN_TZ_INVALID:
            raise ctypes.WinError(ctypes.get_last_error())
        rule = windows_posix_tz(info)
    elif sys.platform.startswith("linux"):
        zone = os.environ.get("TZ")
        if zone == "":
            rule = "UTC0"
        elif zone is not None and _POSIX_TZ.fullmatch(zone):
            rule = zone
            _check_transition_times(rule)
        else:
            path = _zone_file(zone)
            try:
                rule = tzif_footer(path.read_bytes())
            except (OSError, ValueError) as error:
                raise ValueError(f"{zone or path.resolve()}: {error}") from error
    else:
        raise ValueError(f"host timezone discovery is unavailable on {sys.platform}")
    if len(rule) > TZ_MAX:
        raise ValueError(f"host POSIX TZ exceeds the board's {TZ_MAX}-character limit")
    return rule


def time_set_line(tz):
    """Wait for the next host second, then return the TIME SET line stamped with it."""
    now = time.time_ns()
    time.sleep((NANOSECONDS_PER_SECOND - now % NANOSECONDS_PER_SECOND) / NANOSECONDS_PER_SECOND)
    return f"{TIME_VERB} {TIME_SET} {time.time_ns() // NANOSECONDS_PER_SECOND} {tz}"


def parse_time_reply(reply):
    """Read a TIME reply, with unset UTC, local and RTC fields mapped to None."""
    match = _TIME_REPLY.fullmatch(reply)
    if not match:
        if _TIME_ERROR_REPLY.fullmatch(reply):
            raise ValueError(reply)
        raise ValueError("invalid TIME reply")
    utc, tz, local, rtc, drift, synced = match.groups()
    return dict(utc=None if utc == TIME_UNSET else int(utc), tz=tz, local=None if local == TIME_UNSET else local,
                rtc=None if rtc == TIME_UNSET else int(rtc), drift_ms=int(drift), synced_s=int(synced))
