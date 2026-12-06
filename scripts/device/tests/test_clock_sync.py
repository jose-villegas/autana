"""Post-flash clock decisions and the lock held across TIME SET."""
import isolation  # noqa: F401

import contextlib
from pathlib import Path
import sys
import threading
from types import SimpleNamespace
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import device  # noqa: E402
import rtc_time  # noqa: E402


class ClockSyncTests(unittest.TestCase):
    def test_flash_only_sets_when_needed(self):
        now_ns = 1_767_225_600 * rtc_time.NANOSECONDS_PER_SECOND
        connection = object()
        for utc, tz, should_set in (
            (1_767_225_600, "UTC0", False),
            (None, "UTC0", True),
            (1_767_225_600, "CET-1", True),
            (1_767_225_590, "UTC0", True),
            (1_767_225_610, "UTC0", True),
        ):
            with self.subTest(utc=utc, tz=tz), \
                    mock.patch.object(device, "open_when_free", return_value=contextlib.nullcontext(connection)), \
                    mock.patch.object(device, "exchange_time", return_value=("", {"utc": utc, "tz": tz})) as exchange, \
                    mock.patch.object(rtc_time, "host_posix_tz", return_value=("Etc/UTC", "UTC0")), \
                    mock.patch.object(rtc_time.time, "time_ns", return_value=now_ns):
                device.sync_clock_after_flash()
                self.assertEqual(exchange.call_args_list, [mock.call(connection, quick=True)] +
                                 ([mock.call(connection, tz=("Etc/UTC", "UTC0"))] if should_set else []))

    def test_set_usage_reply_names_host_zone(self):
        rule = "<-02>2<-01>,M3.5.0/-1,M10.5.0/0"
        with mock.patch.object(rtc_time, "host_posix_tz", return_value=("America/Nuuk", rule)), \
                mock.patch.object(rtc_time.time, "sleep"), \
                mock.patch.object(rtc_time.time, "time_ns", return_value=946684800000000000), \
                mock.patch.object(device, "exchange", return_value=(["TIME error usage"], True, False)) as exchange:
            with self.assertRaisesRegex(ValueError, "America/Nuuk.*TIME error usage"):
                device.exchange_time(None)
        self.assertEqual(exchange.call_args.args[1], f"TIME SET 946684800 {rule}")

    def test_quick_read_sends_quick_without_waiting(self):
        connection = object()
        reply = "TIME utc=unset tz=UTC0 local=unset rtc=unset drift_ms=0 synced_s=0"
        with mock.patch.object(device, "exchange", return_value=([reply], True, False)) as exchange, \
                mock.patch.object(rtc_time.time, "sleep") as sleep:
            self.assertEqual(device.exchange_time(connection, quick=True)[0], reply)
        exchange.assert_called_once_with(connection, "TIME QUICK", "TIME", ("TIME",), device.EXCHANGE_SECONDS)
        sleep.assert_not_called()

    def test_set_does_not_send_after_lock_loss_during_sleep(self):
        token_live = threading.Event()
        token_live.set()
        held = SimpleNamespace(lost=threading.Event(), board="test", held={"token": "test"},
                               store=SimpleNamespace(check_token=lambda *_: token_live.is_set()))
        connection = mock.Mock()
        connection.write.side_effect = AssertionError("wrote with an expired token")
        with mock.patch.object(device.ACTIVE_LOCK, "held", held, create=True), \
                mock.patch.object(rtc_time.time, "sleep", side_effect=lambda _: token_live.clear()) as sleep, \
                mock.patch.object(rtc_time, "host_posix_tz", return_value=("Etc/UTC", "UTC0")):
            with self.assertRaises(device.LockLost):
                device.exchange_time(connection)
        sleep.assert_called_once()
        connection.write.assert_not_called()
