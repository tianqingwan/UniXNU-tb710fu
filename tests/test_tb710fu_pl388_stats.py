# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Offline parser coverage for mixed auxiliary tables and joined PL388 snapshots."""
import unittest
from unittest.mock import patch

import test_tb710fu_pl387_join as old

ev = old.ev


def table():
    # Simulated 19-row extension. Only the rejected header was recorded on PL387-MM.
    t = dict(synced="0", late="ok", pm="partial_freq", delayed="partial_flat")
    for idx, key in enumerate("pfl"):
        raw = ["d0,3,1a", "dead0212,84,ea"]
        raw += [f"{(400+i)<<16|0x100|i:x},1,{1000+i:x}" for i in range(17)]
        if idx:
            raw[-1] = "1a00110,2,444"
        if idx == 2:
            raw[0], raw[-1] = raw[-1], raw[0]
            raw[1] = "dead0212,85,f2"
        t[key] = f"{1+idx},partial,a1157a75,19"
        t[key+"_rows"] = "/".join(raw)
        t[key+"_flags"] = "LU"+"F"*17 if idx < 2 else "FU"+"F"*16+"L"
    return t


class Auxiliary(unittest.TestCase):
    def test_reordered_independent_rows(self):
        data = ev.ddr_report(table())
        self.assertEqual(data["pm"], "partial_freq")
        self.assertEqual(data["delayed"], "partial_flat")
        late = data["images"]["l"]
        self.assertEqual(len(late["known"]), 18)
        self.assertEqual(late["quarantined"], [dict(kind="U", name="0xdead0212", count=133, ticks=242)])

    def test_bad_labels_and_bounds(self):
        for k, a, b in (("f", "19", "21"), ("p", "a1157a75", "bad"),
                        ("p_flags", "U", "F"), ("p_flags", "LU", "L"),
                        ("l_rows", "85,f2", "85,10000000000000000"),
                        ("l_rows", "85,f2", "ffffffff,f2"), ("p", "partial", "ok"),
                        ("pm", "partial_freq", "freq"), ("delayed", "partial_flat", "partial_lpm"),
                        ("late", "ok", "none"), ("synced", "0", "1")):
            with self.subTest(changed=k, value=b), self.assertRaises(ValueError):
                t = table()
                t[k] = t[k].replace(a, b)
                ev.ddr_report(t)

    def test_quarantine(self):
        t = table()
        t["p"] = "1,partial,a1157a75,5"
        t["p_rows"] = "d0,0,0/12340101,2,3/45670101,3,4/d4,ffffffff,0/3,0,0"
        t["p_flags"] = "LDDSU"
        img = ev.ddr_image(t, "p")
        self.assertEqual(list(img["known"]), ["0xd0"])
        self.assertEqual(len(img["quarantined"]), 4)
        self.assertEqual(ev.ddr_delta(img, ev.ddr_image(t, "f")), "layout")
        t["p_rows"] = t["p_rows"].replace("d0,", "d1,")
        t["p_flags"] = "UDDSU"
        self.assertEqual(ev.ddr_delta(ev.ddr_image(t, "p"), ev.ddr_image(t, "f")), "invalid")

    def test_legacy_header_no_fabricated_rows(self):
        t = dict(synced="0", late="none", pm="none", delayed="none",
                 p="21844804803,unsupported,a1157a75,19", f="none", l="none")
        self.assertFalse(ev.ddr_report(t)["images"]["p"]["known"])
        t["p_rows"] = "d0,0,0"
        with self.assertRaises(ValueError):
            ev.ddr_report(t)

    def test_legacy_stable_and_clock_errors(self):
        t = dict(synced="0", late="early", pm="flat", delayed="none", l="none",
                 p="1,ok,a1157a75,1", f="2,ok,a1157a75,1",
                 p_rows="d0,3,8", f_rows="d0,3,8")
        self.assertEqual(ev.ddr_report(t)["pm"], "flat")
        t.update(pm="regressed", f_rows="d0,3,7")
        self.assertEqual(ev.ddr_report(t)["pm"], "regressed")
        t.update(pm="clock", f=t["p"])
        self.assertEqual(ev.ddr_report(t)["pm"], "clock")


class Join(unittest.TestCase):
    def setUp(self):
        self.raw = old.fixture()
        self.raw["gpu_sleep_status"] = (self.raw["gpu_sleep_status"].replace("v=1", "v=2")
            .replace("late=0", "late=276")+" seal=0 sealed_jobs=0 sealed_fence=0 seal_fault=0")
        self.raw["sleep_ddr_raw"] = ("v=1 seq=2 epoch=42 prepare=123 stage=6 hz=19200000 " +
                                      " ".join(k+"="+v for k, v in table().items()))
        targets = {n: {"address": v} for n, v in
                   zip(("MC4", "SH5", "cx.lvl", "mx.lvl"), (0x50010, 0x50014, 196608, 196612))}
        ctx = patch.object(ev.rpmh, "directory", return_value={"targets": targets})
        ctx.start()
        self.addCleanup(ctx.stop)

    def test_late_only_v2(self):
        r = ev.observe(self.raw, 2, 42, 123)
        self.assertTrue(r["gpu"]["park_restore_reported"])
        self.assertFalse(r["gpu"]["seal_confirmed"])
        self.assertEqual(r["ddr_unsynced"]["delayed"], "partial_flat")
        self.raw["gpu_sleep_status"] = self.raw["gpu_sleep_status"].replace("reason=0", "reason=8")
        self.assertFalse(ev.observe(self.raw, 2, 42, 123)["gpu"]["park_restore_reported"])

    def test_seal_is_shorter_than_hold(self):
        base = self.raw["gpu_sleep_status"].split(" seal=")[0]
        for jobs, fence, fault, ok in ((275, 5800, 0, True), (276, 5907, 0, True), (277, 5907, 0, False),
                                       (276, 0, 0, False), (276, 5907, 1, False)):
            with self.subTest(jobs=jobs, fence=fence, fault=fault):
                self.raw["gpu_sleep_status"] = (base +
                    f" seal=1 sealed_jobs={jobs} sealed_fence={fence} seal_fault={fault}")
                self.assertIs(ev.observe(self.raw, 2, 42, 123)["gpu"]["seal_confirmed"], ok)

    def test_never_use_a_disabled_slot(self):
        self.raw["rpmh_fast"] = self.raw["rpmh_fast"].replace("10,3,", "10,1,").replace(",1,3,0,0,", ",1,1,0,0,")
        with self.assertRaises(ValueError):
            ev.observe(self.raw, 2, 42, 123)


if __name__ == "__main__":
    unittest.main()
