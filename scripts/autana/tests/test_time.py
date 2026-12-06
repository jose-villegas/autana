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
import tempfile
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
        for data in (b"TZif\0\0", b"TZif2\0\n\n", b"TZif2\0\nUTC0"):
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
        localtime = Path("/etc/localtime")
        if not localtime.is_file() or localtime.read_bytes()[:5] not in (b"TZif2", b"TZif3", b"TZif4"):
            self.skipTest("/etc/localtime has no TZif v2+ footer")
        utc = dt.datetime.now(dt.timezone.utc)
        try:
            with mock.patch.dict(os.environ):
                os.environ.pop("TZ", None)
                time.tzset()
                expected = utc.astimezone().utcoffset()
                os.environ["TZ"] = rtc_time.host_posix_tz()[1]
                time.tzset()
                self.assertEqual(utc.astimezone().utcoffset(), expected)
        finally:
            time.tzset()

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux timezone API")
    def test_linux_env(self):
        for env, expected in (("UTC0", "UTC0"), ("EST5EDT,M3.2.0/2,M11.1.0/2", "EST5EDT,M3.2.0/2,M11.1.0/2"),
                              ("Etc/UTC", "UTC0"), (":Etc/UTC", "UTC0")):
            with self.subTest(env=env), mock.patch.dict(os.environ, {"TZ": env}):
                self.assertEqual(rtc_time.host_posix_tz()[1], expected)

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux timezone API")
    def test_empty_tz_is_utc_without_reading_localtime(self):
        with mock.patch.dict(os.environ, {"TZ": ""}), mock.patch.object(rtc_time, "_zone_file") as zone_file:
            self.assertEqual(rtc_time.host_posix_tz()[1], "UTC0")
        zone_file.assert_not_called()

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux timezone API")
    def test_linux_zone_files(self):
        with tempfile.TemporaryDirectory() as root, mock.patch.dict(os.environ, {"TZDIR": root}):
            path = Path(root) / "Region"
            path.mkdir()
            for name, tz in (("Fixed", "<+0530>-5:30"), ("UTC", "UTC0"),
                             ("Long", "<" + "A" * rtc_time.TZ_MAX + ">0")):
                (path / name).write_bytes(f"TZif2\0\n{tz}\n".encode("ascii"))
            for name, expected in (("Region/Fixed", "<+0530>-5:30"), (":Region/UTC", "UTC0")):
                with self.subTest(name=name), mock.patch.dict(os.environ, {"TZ": name}):
                    self.assertEqual(rtc_time.host_posix_tz()[1], expected)
            for name, error in (("Region/../Region/UTC", "cannot find zoneinfo"),
                                ("Region/Missing", "cannot find zoneinfo"), ("Region/Long", "character limit")):
                with self.subTest(name=name), mock.patch.dict(os.environ, {"TZ": name}), \
                        self.assertRaisesRegex(ValueError, error):
                    rtc_time.host_posix_tz()[1]

    @unittest.skipUnless(sys.platform == "win32", "Windows timezone API")
    def test_windows_runtime(self):
        rule = rtc_time.host_posix_tz()[1]
        year = dt.datetime.now().year
        for month in (1, 7):
            utc = dt.datetime(year, month, 1, tzinfo=dt.timezone.utc)
            expected = dt.datetime.fromtimestamp(utc.timestamp()).astimezone().utcoffset()
            with self.subTest(month=month):
                self.assertEqual(windows_rule_offset(rule, utc), expected)

    def test_windows_end_of_day_rounds_up(self):
        info = windows_info(-60, (0, 10, 0, 5, 23, 59, 59, 999), (0, 3, 0, 5, 2))
        self.assertTrue(rtc_time.windows_posix_tz(info).endswith("M10.5.0/24"))

    def test_tzif_leaves_grammar_to_board(self):
        for tz in ("bad text", "CET-1CEST,M3.5.0/-1,M10.5.0/3", f"CET-1CEST,M3.5.0/{rtc_time.MAX_TRANSITION_HOUR + 1},M10.5.0/3"):
            with self.subTest(tz=tz):
                self.assertEqual(rtc_time.tzif_footer(f"TZif3\0\n{tz}\n".encode("ascii")), tz)

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux timezone API")
    def test_extended_transition_zone_files(self):
        with tempfile.TemporaryDirectory() as root, mock.patch.dict(os.environ, {"TZDIR": root}):
            for name, rule in (
                ("Asia/Jerusalem", "IST-2IDT,M3.4.4/26,M10.5.0"),
                ("America/Nuuk", "<-02>2<-01>,M3.5.0/-1,M10.5.0/0"),
            ):
                path = Path(root) / name
                path.parent.mkdir()
                path.write_bytes(f"TZif3\0\n{rule}\n".encode("ascii"))
                with mock.patch.dict(os.environ, {"TZ": name}):
                    self.assertEqual(rtc_time.host_posix_tz(), (name, rule))

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux timezone API")
    def test_linux_raw_tz_leaves_grammar_to_board(self):
        rule = "CET-1CEST,M3.5.0/-1,M10.5.0/3"
        with mock.patch.dict(os.environ, {"TZ": rule}):
            self.assertEqual(rtc_time.host_posix_tz(), (rule, rule))

    def test_time_line_rejects_console_control_characters(self):
        for tz in ("UTC0\nRESET", "UTC0\rRESET", "UTC0\0"):
            with self.subTest(tz=tz), mock.patch.object(rtc_time.time, "sleep") as sleep:
                with self.assertRaisesRegex(ValueError, "ASCII console line"):
                    rtc_time.time_set_line(tz)
                sleep.assert_not_called()

    def test_time_line_uses_second_after_sleep(self):
        with mock.patch.object(rtc_time.time, "time_ns", side_effect=[1700000000125000000, 1700000001003000000]):
            with mock.patch.object(rtc_time.time, "sleep") as sleep:
                self.assertEqual(rtc_time.time_set_line("UTC0"), "TIME SET 1700000001 UTC0")
        sleep.assert_called_once_with(0.875)


class TimeReplyTests(unittest.TestCase):
    def test_shared_wire_examples(self):
        fixture = rtc_time.REPO / "launcher/test/suites/clock_time_replies.inc"
        samples = dict(re.findall(r'^#define (TIME_SAMPLE_\w+) "([^"]+)"$', fixture.read_text(), re.M))
        for name, expected in (
            ("UNSET", dict(utc=None, tz="UTC0", local=None, rtc=None, drift_ms=0, synced_s=0)),
            ("SET", dict(utc=946684800, tz="UTC0", local="2000-01-01T00:00:00",
                         rtc=946684800, drift_ms=0, synced_s=10)),
            ("NEGATIVE", dict(utc=946684800, tz="UTC0", local="2000-01-01T00:00:00",
                              rtc=946684800, drift_ms=-42, synced_s=10)),
            ("LONGEST", dict(utc=None, tz="<" + "A" * (rtc_time.TZ_MAX - 3) + ">0", local=None,
                             rtc=None, drift_ms=0, synced_s=0)),
        ):
            with self.subTest(name=name):
                self.assertEqual(rtc_time.parse_time_reply(samples["TIME_SAMPLE_" + name]), expected)
        for word in ("usage", "range", "rtc", "tz"):
            reply = samples["TIME_SAMPLE_ERROR_" + word.upper()]
            with self.assertRaisesRegex(ValueError, f"^TIME error {word}$"):
                rtc_time.parse_time_reply(reply)
        longest = samples["TIME_SAMPLE_LONGEST"]
        for reply in (longest.replace("tz=", "tz=A"), longest + " junk", "TIME error rtc junk"):
            with self.subTest(reply=reply), self.assertRaisesRegex(ValueError, "^invalid TIME reply$"):
                rtc_time.parse_time_reply(reply)


class TimeCommandTests(unittest.TestCase):
    reply = "TIME utc=unset tz=UTC0 local=unset rtc=unset drift_ms=0 synced_s=0"
    fields = dict(utc=None, tz="UTC0", local=None, rtc=None, drift_ms=0, synced_s=0)

    def test_time_cli(self):
        result = subprocess.CompletedProcess([], 0, json.dumps(dict(reply=self.reply, fields=self.fields)), "")
        for flags in ([], ["--json"], ["--read", "--json"]):
            forward = ["--read"] if "--read" in flags else []
            with self.subTest(flags=flags), mock.patch.object(autana, "refused_as_busy", return_value=False), \
                    mock.patch.object(autana, "read_device", return_value=result) as read, \
                    contextlib.redirect_stdout(io.StringIO()) as output:
                self.assertEqual(autana.COMMANDS["time"](flags), 0)
                read.assert_called_once_with("time", "--reply-json", *forward)
                if "--json" in flags:
                    self.assertEqual(json.loads(output.getvalue()), self.fields)
                else:
                    self.assertEqual(output.getvalue().strip(), self.reply)

    def test_usage(self):
        for args in (["--read", "--read"], ["--json", "--json"]):
            with self.subTest(args=args), self.assertRaises(SystemExit) as error:
                autana.COMMANDS["time"](args)
            self.assertIn("usage: autana time", str(error.exception))

    def test_time_rejects_unknown_flag(self):
        with mock.patch.object(autana, "read_device") as read, self.assertRaises(SystemExit) as error:
            autana.COMMANDS["time"](["--read", "--bad"])
        self.assertEqual(str(error.exception), "autana time: unknown flag --bad")
        read.assert_not_called()

    def test_device_failure_and_invalid_reply(self):
        for code, expected in ((7, 7), (0, 1)):
            result = subprocess.CompletedProcess([], code, "bad reply", "device note")
            with self.subTest(code=code), mock.patch.object(autana, "refused_as_busy", return_value=False), \
                    mock.patch.object(autana, "read_device", return_value=result), \
                    contextlib.redirect_stderr(io.StringIO()) as errors:
                self.assertEqual(autana.COMMANDS["time"]([]), expected)
                self.assertIn("device note", errors.getvalue())
                if not code:
                    self.assertIn("invalid TIME reply", errors.getvalue())

    def test_busy(self):
        with mock.patch.object(autana, "refused_as_busy", return_value=True), \
                mock.patch.object(autana, "read_device") as read:
            self.assertEqual(autana.COMMANDS["time"]([]), autana.EXIT_BUSY)
        read.assert_not_called()

    def test_time_completion(self):
        self.assertEqual(autana.completion_candidates("time --", "--"), ["--json", "--read"])


if __name__ == "__main__":
    unittest.main()
