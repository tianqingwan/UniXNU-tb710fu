# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Synthetic input only. Never open a real service, audio endpoint or device."""
import json
from pathlib import Path
import plistlib
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import tb710fu_pl382_power as t


BATT = "Now drawing from 'Battery Power'\n"
NOW = (110000, 45000)
ROW = dict(ExternalConnected=False, AppleRawExternalConnected=False, IsCharging=False,
           Tb710fuBatteryPowerValid=True, Tb710fuPowerCycle=43, Tb710fuNotifyUsbCount=5,
           Tb710fuPowerSampleContinuousMs=100000, Tb710fuPowerSampleAwakeMs=35000,
           Tb710fuUsbInputPowerValid=False, Tb710fuUsbInputStatus=1,
           Tb710fuUcsiStatusValid=True, Tb710fuUcsiStatus=0,
           InstantAmperage=2**32 - 300, Voltage=4000,
           BatteryData=dict(RemainingCapacity=5600, FullChargeCapacity=8000, StateOfCharge=70,
                            InstantAmperage=-300))
ASSERT = """Assertion status system-wide:
   UserIsActive 1
   PreventUserIdleSystemSleep 1
   PreventSystemSleep 0
Listed by owning process:
   pid 4(powerd): [0x82] 00:11:01 PreventUserIdleSystemSleep named: "secret"
   pid 7(coreaudiod): [0x91] 00:09:24 PreventUserIdleSystemSleep named: "secret"
   pid 8(secret): [0x92] 00:09:20 UserIsActive named: "secret"
No kernel assertions.
"""


def check(**updates):
    return t.endpoint(dict(ROW, **updates), BATT, NOW)


class Power382(unittest.TestCase):
    def test_cap_and_settings_keep_absence(self):
        self.assertEqual(t.profiles("Capabilities for AC Power:\n powernap\n sleep\n", "cap"),
                         {"ac": ["powernap", "sleep"]})
        custom = "Battery Power:\n sleep 1\n powernap 1\nAC Power:\n sleep 0\n unknown 5"
        self.assertEqual(t.profiles(custom, "custom"),
                         {"battery": {"sleep": 1, "powernap": 1}, "ac": {"sleep": 0}})
        live = "System-wide power settings:\nCurrently in use:\n sleep 1 (sleep prevented by secret)"
        self.assertEqual(t.profiles(live, "live"), {"current": {"sleep": 1}})

    def test_assertions(self):
        result = t.assertions(ASSERT)
        self.assertEqual(result["system"]["PreventSystemSleep"], 0)
        self.assertEqual(result["owners"]["UserIsActive"], {"other": 1})
        self.assertEqual(result["audio_sleep_holds_seen"], 1)
        self.assertFalse(result["kernel_present"])
        self.assertNotIn("secret", json.dumps(result))
        self.assertIsNone(t.assertions("")["audio_sleep_holds_seen"])

    def test_activity_separate_from_trace(self):
        r = t.wake_activity("Sleep Count: 5\nDark Wake Count: 3\nUser Wake Count: 2",
                            " [0] wake at secret\n[1] wakeorpoweron at secret")
        self.assertEqual(r["pmset_counts"], {"sleep": 5, "dark_wake": 3, "user_wake": 2})
        self.assertEqual(r["scheduled_seen"], {"wake": 1, "wakeorpoweron": 1})
        self.assertIsNone(t.wake_activity("", "")["pmset_counts"])
        a = "seq=2 stage=6 ready=4095 fault=2"
        b = "v=2 seq=5 status=restored first_irq=513 confirmed=1"
        self.assertIsNone(t.pm_cycle(a, a, "v=2 seq=0 status=init")["wake_trace"])
        self.assertTrue(t.pm_cycle(a, a, b)["audio_parked_bit"])
        self.assertTrue(t.pm_cycle(a, a, b)["audio_recovery_fault"])
        self.assertIsNone(t.pm_cycle("seq=1", a, b)["audio_parked_bit"])

    def test_schedule_dedup_and_session(self):
        x = "[0] wake at 01/02/27 01:23:45 by secret\n"
        data = t.wake_activity("", x + x + x.replace("[0]", "[1]"))
        self.assertEqual(data["scheduled_seen"], {"wake": 2})
        self.assertEqual(data["scheduled_distinct_wake_times"], 1)
        self.assertEqual(data["scheduled_duplicate_indices"], 1)
        self.assertNotIn("01:23", json.dumps(data))
        self.assertIsNone(t.session(b"00000000-0000-0000-0000-000000000000"))
        self.assertIsNone(t.session(b"not valid"))
        self.assertIsNone(t.endpoint(ROW, BATT + BATT, NOW)["supply"]["pmset"])

    def test_signed_current_and_gauge(self):
        r = check()
        self.assertEqual(r["battery"]["net_mw"], -1200)
        self.assertEqual(r["endpoint"], "battery_candidate")
        self.assertEqual(t.signed(2**64 - 900), -900)
        self.assertEqual(t.signed(0), 0)
        self.assertIsNone(t.signed(True))
        self.assertIsNone(t.signed(2**31))
        for update in [dict(Tb710fuPowerCycle=0), dict(Tb710fuNotifyUsbCount=None),
                       dict(Tb710fuBatteryPowerValid=False), dict(Voltage=False),
                       dict(BatteryData={}, AppleRawCurrentCapacity=4000),
                       dict(InstantAmperage=42), dict(AppleRawExternalConnected=0),
                       dict(Tb710fuUcsiStatusValid=False), dict(Tb710fuPowerSampleContinuousMs=0)]:
            self.assertEqual(check(**update)["endpoint"], "unknown", update)
        self.assertEqual(t.endpoint({}, "", None)["endpoint"], "unknown")

    def test_pre_wake_stale_future_and_missing_clock(self):
        for now in [(200000, 135000), (110000, 44000), (90000, 25000), (100000, 34999)]:
            self.assertEqual(t.endpoint(ROW, BATT, now)["endpoint"], "stale_or_crossed_sleep")
        self.assertEqual(t.endpoint(ROW, BATT, None)["endpoint"], "unknown")
        self.assertEqual(t.endpoint(ROW, BATT, (190000, 125002))["endpoint"], "battery_candidate")

    def test_usb_overrides_negative_current(self):
        for update in [dict(ExternalConnected=True), dict(IsCharging=True),
                       dict(Tb710fuUcsiStatus=1 << 19), dict(Tb710fuUcsiStatus=3 << 19),
                       dict(Tb710fuUsbInputStatus=5), dict(Tb710fuUsbInputPowerValid=True)]:
            self.assertEqual(check(**update)["endpoint"], "external_or_usb", update)
        ac = t.endpoint(ROW, "Now drawing from 'AC Power'\n", NOW)
        self.assertEqual(ac["endpoint"], "external_or_usb")
        r = check(Tb710fuUsbInputPowerValid=True, Tb710fuUsbInputStatus=6,
                  Tb710fuUsbInputVoltageMv=9000, Tb710fuUsbInputCurrentMa=1500,
                  Tb710fuUcsiStatus=1 << 19)
        self.assertEqual(r["supply"]["input_mw"], 13500)
        self.assertEqual(r["battery"]["net_mw"], -1200)

    def test_read_only_and_private(self):
        def fake(args, **kwargs):
            self.assertLessEqual(kwargs["timeout"], 5)
            if args[0] == t.PMSET:
                self.assertEqual(args[1], "-g")
                return {"batt": BATT.encode(), "assertions": ASSERT.encode()}.get(args[2], b"secret")
            if args[0] == t.SYSCTL:
                self.assertEqual(args[1], "-n")
                self.assertNotIn("=", args[2])
                if args[2] == "kern.bootsessionuuid":
                    return b"00112233-4455-6677-8899-aabbccddeeff\n"
                return b"seq=1 stage=6 private=secret"
            if args[0] == "/usr/sbin/ioreg":
                return plistlib.dumps([dict(ROW, Serial="secret")])
            self.assertEqual(args[-1], "--hal-flags")
            return b"- 1\n"

        with patch.object(t.subprocess, "check_output", side_effect=fake), patch.object(t, "clocks", return_value=NOW):
            result = t.capture()
        self.assertNotIn("secret", json.dumps(result))
        self.assertNotIn("00112233-", json.dumps(result))
        self.assertTrue(result["snapshot"]["boot_unchanged"])
        self.assertEqual(len(result["snapshot"]["session"]), 64)
        self.assertEqual(result["endpoint"], "battery_candidate")
        self.assertTrue(result["audio"]["default_output_running"])
        self.assertIsNone(result["audio"]["default_input_running"])

    def test_missing_evidence_and_timeouts(self):
        with patch.object(t.subprocess, "check_output", side_effect=subprocess.TimeoutExpired("private", 1)), \
                patch.object(t, "clocks", return_value=None):
            result = t.capture()
        self.assertEqual(result["endpoint"], "unknown")
        self.assertIsNone(result["pm"]["journal_unchanged"])
        self.assertIsNone(result["audio"]["default_output_running"])
        self.assertNotIn("private", json.dumps(result))
        self.assertIn("battery_row", result["missing"])


if __name__ == "__main__":
    unittest.main()
