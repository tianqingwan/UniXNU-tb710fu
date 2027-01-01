# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Exercise USB eligibility and contrasts without hardware access."""
import copy
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import tb710fu_pl386_usb as usb


def drain(**changes):
    d = dict(ms="2000", cdc="2", soc="80->79", mv="4000->3999", ma="-200->-190",
             ext="1->1", usb_v="1", seq="1", session="7->7", keep="1", park="0",
             resumed="1", batt_seq="10->11", batt_ok="1->1")
    return dict(d, **changes)


def reading(a="ac", b="ac", **kwargs):
    power = [dict(source=a, utc="1798820100000"), dict(source=b, utc="1798820105000")]
    return usb.classify(drain(**kwargs), 1, power)


def row(n, reading):
    domains = dict(masked_ticks=100*n, masked={k: dict(ticks=40*n) for k in usb.rpmh.DOMAINS})
    domains["masked"]["adsp"] = None
    return dict(status="observed", seq=n, usb=reading, profile=dict.fromkeys(usb.PROFILE, 1),
                eligible=not reading["issues"], _run=n, _boot=(1, 1), _start=n-1, _end=n,
                _wifi_in=n-1, _wifi_out=n, _prepare=n*200, _finished=n*200+100, domains=domains)


class UsbContrast(unittest.TestCase):
    def test_legacy_unknown(self):
        legacy = {k: v for k, v in drain().items() if k not in usb.USB}
        a = usb.classify(legacy, 1, [dict(source="ac", utc=10), dict(source="ac", utc=3000)])
        self.assertEqual(a["issues"], ["legacy_no_session_or_action"])
        self.assertIsNone(a["session"])
        self.assertIsNone(a["usb_power"])
        self.assertIsNone(a["action"])

    def test_auto_and_forced(self):
        self.assertEqual(reading()["action"], "kept")
        self.assertEqual(reading(session="0->0", keep="0", park="1")["action"], "park_confirmed")
        self.assertFalse(reading(session="0->0", cdc="1")["issues"])
        self.assertFalse(reading(cdc="0", keep="0", park="1", session="7->8")["issues"])
        for fields in [dict(session="-1->0"), dict(session="0->0"), dict(session="7->8"),
                       dict(session="7->0", cdc="0", keep="0", park="1"),
                       dict(keep="0", park="1"), dict(park="1"), dict(resumed="-1"),
                       dict(resumed="0"), dict(batt_ok="0->1"), dict(batt_seq="7->6")]:
            self.assertTrue(reading(**fields)["issues"], fields)
        for code in ("-1", "0", "2", "3"):
            self.assertTrue(reading(cdc="0", keep="0", park=code)["issues"])

    def test_no_inferred_power(self):
        cable = reading(session="0->0", keep="0", park="1")
        self.assertFalse(cable["issues"])
        self.assertIsNone(cable["cable_present"])
        self.assertIsNone(cable["soc_delta_pp"])
        self.assertTrue(reading("ac", "battery", ext="1->0")["issues"])
        self.assertTrue(reading("battery", "battery")["issues"])
        missing = reading("battery", "battery", ext="-1->0", batt_ok="0->1",
                          batt_seq="0->7", soc="-1->80", mv="0->4080")
        self.assertIn("battery_sample_invalid", missing["issues"])
        self.assertIsNone(missing["soc_delta_pp"])
        self.assertIsNone(missing["refresh"])
        self.assertTrue(reading(batt_seq="0->0")["issues"])
        d = reading("battery", "battery", ext="0->0", batt_seq="10->10")
        self.assertEqual(d["refresh"], "unchanged")
        self.assertIsNone(d["soc_delta_pp"])
        d = reading("battery", "battery", ext="0->0")
        self.assertEqual(d["soc_delta_pp"], -1)
        self.assertIsNone(d["energy_change"])
        self.assertIsNone(d["current_ma"])

    def test_bad_metadata(self):
        for values in [dict(session="4294967296->0"), dict(ms="6000"), dict(seq="0"),
                       dict(keep="2"), dict(cdc="3"), dict(usb_v="2"), dict(park="4")]:
            with self.assertRaises(ValueError):
                reading(**values)
        with self.assertRaises(ValueError):
            usb.fields({"sleep_drain": "cdc=1 cdc=2"}, "sleep_drain")
        with self.assertRaises(ValueError):
            usb.classify(dict(ms="100", cdc="2", ext="1->1", seq="1"), 1,
                         [dict(source="ac", utc=1), dict(source="ac", utc=102)])

    def test_contrast_and_confounds(self):
        a = row(1, reading())
        b = row(2, reading(cdc="0", keep="0", park="1", session="7->8"))
        b["domains"]["masked"]["apss"]["ticks"] = 90
        c = usb.compare(a, b)
        self.assertEqual(c["status"], "contrast")
        self.assertEqual(c["masked_delta_pp"]["apss"], 5)
        self.assertIsNone(c["masked_delta_pp"]["adsp"])
        for k in usb.PROFILE:
            other = copy.deepcopy(b)
            other["profile"][k] = 2
            self.assertIn("different_" + k, usb.compare(a, other)["issues"])
        for k in ("seq", "_boot", "_run", "_prepare", "_wifi_in", "_start"):
            other = dict(b, **{k: (2, 2) if k == "_boot" else a[k]})
            self.assertIn("discontinuous_pair", usb.compare(a, other)["issues"])
        self.assertEqual(usb.compare(a, row(2, reading(cdc="1")))["status"], "excluded")
        both = reading("battery", "battery", ext="0->0", session="0->0", keep="0", park="1")
        self.assertEqual(usb.compare(a, row(2, both))["status"], "mixed")
        b["usb"]["session"] = [11, 12]
        self.assertIn("different_host_generation", usb.compare(a, b)["issues"])

    def test_missing_or_forged(self):
        with patch.object(usb.evidence.once, "load", return_value={"data": {}, "sha256": "0"*64}):
            self.assertEqual(usb.audit(["fake"])["status"], "incomplete")

    @unittest.skipUnless(os.getenv("PL385_USB_CAPTURE"), "optional owner captures")
    def test_owner_replay(self):
        root = Path(os.environ["PL385_USB_CAPTURE"])
        dirs = [root / "default", root / "wifi"]
        r = usb.audit(dirs)
        self.assertEqual(r["status"], "incomplete")
        self.assertIn("different_wifi_mode", r["adjacent"][0]["issues"])
        for item in r["rounds"]:
            self.assertEqual(item["issues"], ["legacy_no_session_or_action"])
            self.assertEqual(item["domains"]["pattern"], "apss_positive_soc_flat")
        # Exercise the same full validator on explicitly synthetic additions.
        original = usb.evidence.once.load
        def load(d, name):
            data = usb.evidence.unseal(original(d, name))
            if name == "after":
                raw = data["item"]["raw"]
                ext = drain(seq=str(usb.evidence.stamp(data["item"])[2]))
                raw["sleep_drain"] += "".join(" " + k + "=" + ext[k] for k in sorted(usb.USB))
            return usb.evidence.seal(data)
        with patch.object(usb.evidence.once, "load", side_effect=load):
            r = usb.audit(dirs)
            self.assertTrue(all(x["eligible"] for x in r["rounds"]))
            self.assertIn("different_wifi_mode", r["adjacent"][0]["issues"])


if __name__ == "__main__":
    unittest.main()
