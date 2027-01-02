# SPDX-License-Identifier: BSD-2-Clause-Patent
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import tb710fu_pl388_experiment as run


class Review(unittest.TestCase):
    def setUp(self):
        counts = {k: dict(count=0, ticks=0) for k in ("cxsd", "ddr", "aosd")}
        self.row = dict(eligible=True, seq=7, epoch=34, kernel="K", guest="inline",
                        tier=1, ufs=2, wake_s=60, external="0->0", cdc_policy=2,
                        wifi_diagnostics={}, rsc=dict(status="readback_verified"), plan=[{}]*5,
                        domains=dict(masked_ticks=48*run.HZ, pm=counts.copy(),
                                     masked=dict(counts, apss=dict(ticks=47*run.HZ), adsp=None)))
        self.pair = dict(seq=7, epoch=34, kernel="K", experiment=2,
                         votes=dict(status="observed"), fast={}, late="ok", ddr_unsynced=dict(late="ok"),
                         gpu=dict(version=2, park_restore_reported=True, late=276, seal=0,
                                  sealed_jobs=0, sealed_fence=0, seal_fault=0),
                         subsystem=dict(apss="ok", adsp="active_boundary"),
                         shared={k: dict.fromkeys(run.joined.DOMAINS, "zero")
                                 for k in ("inner", "pm", "delayed")})
        self.c = dict(exp="2", wake="2", park="0", unpark="0", blocked="0", exp_err="0",
                      exp_applied="1", exp_pass="7", exp_zero="6", exp_changed="0")
        self.j = dict(requested="300060", open="1", irq_bits="2", wake="2", priority_hook="1",
                      handoff_at="1", priority_at="12", masked_at="13", dispatch="14",
                      calls="1", pd="0", inl="1", inline_at="30", reset_at="0", known="2", awake="0")

    def review(self):
        return run.review(self.row, self.pair, self.c, self.j, dict(faults="0"))

    def test_delayed(self):
        self.assertTrue(self.review()["all_windows_flat"])
        self.pair["shared"]["delayed"]["DDR"] = "growth"
        self.assertFalse(self.review()["all_windows_flat"])
        for label in ("interval", "missing", "none", "clock"):
            self.pair["shared"]["delayed"]["DDR"] = label
            with self.assertRaises(ValueError):
                self.review()

    def test_reject(self):
        for obj, k, val in ((self.pair, "late", "early"), (self.row, "external", "0->1"),
                            (self.row, "plan", [{}]*4), (self.c, "exp_err", "1"),
                            (self.pair["gpu"], "seal_fault", 1), (self.c, "exp_changed", "4"),
                            (self.j, "calls", "2"), (self.j, "known", "0"), (self.j, "awake", "2"),
                            (self.row["rsc"], "status", "limited"), (self.pair["votes"], "status", "incomplete"),
                            (self.row["domains"]["masked"]["ddr"], "ticks", 13)):
            old, obj[k] = obj[k], val
            with self.subTest(field=k), self.assertRaises(ValueError):
                self.review()
            obj[k] = old

    def test_third(self):
        self.row["plan"] = [{}]*7
        self.c.update(exp="3", exp_pass="15", exp_cx="9", exp_mx="8", exp_zero="14")
        self.pair.update(experiment=3)
        self.pair["gpu"].update(cx=9, mx=8, proxy=1, proxy_addresses_match=True,
                                seal_confirmed=True, seal=1, sealed_jobs=250, sealed_fence=330)
        self.assertTrue(self.review()["all_windows_flat"])
        self.c.update(exp_cx="6")
        with self.assertRaises(ValueError):
            self.review()
        self.c.update(exp_cx="9", exp_changed="2")
        with self.assertRaises(ValueError):
            self.review()
