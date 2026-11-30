"""Wall-clock timezone derivation, host offset and console transport tests."""
import contextlib
import datetime as dt
import io
import json
import subprocess
import os
from pathlib import Path
import re
import sys
import time
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "device" / "tests"))
import isolation  # noqa: E402,F401

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import autana
import rtc_time


def windows_info(bias, standard=(), daylight=(), *, daylight_bias=-60, disabled=False):
    info = rtc_time.DynamicTimeZoneInformation()
    info.bias = bias
    info.standard_date = rtc_time.SystemTime(*standard)
    info.daylight_date = rtc_time.SystemTime(*daylight)
    info.daylight_bias = daylight_bias
    info.dynamic_disabled = disabled
    return info


def windows_rule_offset(rule, utc):
    """Evaluate the generated numeric names and recurring M rules in UTC."""
    def bias(text):
        hour, colon, minute = text.lstrip("+-").partition(":")
        return dt.timedelta(minutes=(-1 if text.startswith("-") else 1) *
                            (int(hour) * 60 + (int(minute) if colon else 0)))

    def transition(text, prior_bias):
        date, _, times = text.partition("/")
        month, week, weekday = map(int, date[1:].split("."))
        first = dt.datetime(utc.year, month, 1, tzinfo=dt.timezone.utc)
        day = first + dt.timedelta(days=(weekday - first.isoweekday()) % 7 + 7 * (week - 1))
        if day.month != month:
            day -= dt.timedelta(days=7)
        return day + bias(times) + prior_bias

    offsets = re.findall(r"<[^>]+>([+-]?\d+(?::\d+)?)?", rule)
    std_bias = bias(offsets[0])
    if len(offsets) == 1:
        return -std_bias
    dst_bias = bias(offsets[1]) if offsets[1] else std_bias - dt.timedelta(hours=1)
    _, daylight, standard = rule.split(",")
    start, end = transition(daylight, std_bias), transition(standard, dst_bias)
    active = start <= utc < end if start < end else utc >= start or utc < end
    return -(dst_bias if active else std_bias)


class TimezoneTests(unittest.TestCase):
    def test_tzif_footer(self):
        tz = "CET-1CEST,M3.5.0,M10.5.0/3"
        for version in b"234":
            data = b"TZif" + bytes([version]) + b"\0\n\0\n" + tz.encode("ascii") + b"\n"
            self.assertEqual(rtc_time.tzif_footer(data), tz)
        for data in (b"TZif\0\0", b"TZif2\0\n\n", b"TZif2\0\nbad text\n", b"TZif2\0\nUTC0"):
            with self.assertRaises(ValueError):
                rtc_time.tzif_footer(data)

    def test_windows_transitions(self):
        standard = (0, 10, 0, 5, 3)
        daylight = (0, 3, 0, 5, 2)
        self.assertEqual(rtc_time.windows_posix_tz(windows_info(-60, standard, daylight)),
                         "<+01>-1<+02>,M3.5.0/2,M10.5.0/3")
        south = rtc_time.windows_posix_tz(windows_info(-630, (0, 4, 0, 1, 3),
                                                      (0, 10, 0, 1, 2, 30), daylight_bias=-30))
        self.assertEqual(south, "<+1030>-10:30<+11>-11,M10.1.0/2:30,M4.1.0/3")
        self.assertEqual(windows_rule_offset(south, dt.datetime(2026, 1, 1, tzinfo=dt.timezone.utc)),
                         dt.timedelta(hours=11))
        self.assertEqual(windows_rule_offset(south, dt.datetime(2026, 7, 1, tzinfo=dt.timezone.utc)),
                         dt.timedelta(hours=10, minutes=30))

    def test_windows_fixed_and_absolute(self):
        self.assertEqual(rtc_time.windows_posix_tz(windows_info(-330)), "<+0530>-5:30")
        self.assertEqual(rtc_time.windows_posix_tz(windows_info(0)), "<+00>0")
        info = windows_info(-60, (0, 10, 0, 5, 3), (2026, 3, 0, 28, 2))
        with self.assertRaisesRegex(ValueError, "absolute"):
            rtc_time.windows_posix_tz(info)
        info.dynamic_disabled = True
        info.standard_bias = -30
        self.assertEqual(rtc_time.windows_posix_tz(info), "<+0130>-1:30")

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux timezone API")
    def test_linux_runtime(self):
        utc = dt.datetime.now(dt.timezone.utc)
        expected = utc.astimezone().utcoffset()
        tz = rtc_time.host_posix_tz()
        try:
            with mock.patch.dict(os.environ, {"TZ": tz}):
                time.tzset()
                self.assertEqual(utc.astimezone().utcoffset(), expected)
        finally:
            time.tzset()

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux timezone API")
    def test_linux_env(self):
        for env, expected in (("UTC0", "UTC0"), ("EST5EDT,M3.2.0/2,M11.1.0/2", "EST5EDT,M3.2.0/2,M11.1.0/2"),
                              ("Etc/UTC", "UTC0"), (":Etc/UTC", "UTC0")):
            with self.subTest(env=env), mock.patch.dict(os.environ, {"TZ": env}):
                self.assertEqual(rtc_time.host_posix_tz(), expected)

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux timezone API")
    def test_linux_unrecognized_environment_uses_localtime(self):
        expected = rtc_time.tzif_footer(Path("/etc/localtime").read_bytes())
        with mock.patch.dict(os.environ, {"TZ": "unrecognized"}):
            self.assertEqual(rtc_time.host_posix_tz(), expected)

    @unittest.skipUnless(sys.platform == "win32", "Windows timezone API")
    def test_windows_runtime(self):
        utc = dt.datetime.now(dt.timezone.utc)
        self.assertEqual(windows_rule_offset(rtc_time.host_posix_tz(), utc), utc.astimezone().utcoffset())

    def test_time_line_uses_second_after_sleep(self):
        with mock.patch.object(rtc_time.time, "time_ns", side_effect=[1700000000125000000, 1700000001003000000]):
            with mock.patch.object(rtc_time.time, "sleep") as sleep:
                self.assertEqual(rtc_time.time_set_line("UTC0"), "TIME SET 1700000001 UTC0")
        sleep.assert_called_once_with(0.875)


class TimeCommandTests(unittest.TestCase):
    def test_time_cli(self):
        reply = "TIME utc=unset tz=UTC0 local=unset rtc=unset drift_ms=0 synced_s=0"
        result = subprocess.CompletedProcess([], 0, reply + "\n", "")
        with mock.patch.object(autana, "refused_as_busy", return_value=False):
            with mock.patch.object(autana, "read_device", return_value=result) as read:
                with contextlib.redirect_stdout(io.StringIO()) as output:
                    self.assertEqual(autana.COMMANDS["time"](["--read", "--json"]), 0)
                read.assert_called_once_with("time", "--read")
                self.assertEqual(json.loads(output.getvalue()),
                                 dict(utc=None, tz="UTC0", local=None, rtc=None, drift_ms=0, synced_s=0))

    def test_time_completion(self):
        self.assertEqual(autana.completion_candidates("time --", "--"), ["--json", "--read"])


if __name__ == "__main__":
    unittest.main()
