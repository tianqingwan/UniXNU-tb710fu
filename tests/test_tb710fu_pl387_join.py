# SPDX-License-Identifier: BSD-2-Clause-Patent
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import tb710fu_pl387_evidence as ev


def fixture():
    word = "10,3,30200,800c8104,0,0,1,3,0,0,10008,50010,1,10108,50014,0"
    frame = "v=1 seq=2 epoch=42 "
    shared = frame+"prepare=123 stage=6 hz=19200000 late=ok "
    return dict(rpmh_fast=frame+"mc4=50010 sh5=50014 "+" ".join("f%d=%s" % (i, word) for i in range(4)),
                rpmh_db="ready=1",
                gpu_sleep_status="v=1 seq=2 epoch=7 phase=3 park=1 reason=0 late=0 restore=1 fatal=0 "
                    "proxy=1 cx=7 mx=7 cx_addr=196608 mx_addr=196612 vote=1 level=1 timeout=0 slumber=0 rails=0",
                sleep_stats_raw=shared+"pm=zero,flat,growth inner=zero,interval,zero "
                    "delayed=flat,flat,flat apss=ok adsp=invalid",
                sleep_ddr_raw=shared+"synced=0 pm=invalid delayed=invalid")


class Join(unittest.TestCase):
    def setUp(self):
        targets = {n: {"address": v} for n, v in
                   zip(("MC4", "SH5", "cx.lvl", "mx.lvl"), (0x50010, 0x50014, 196608, 196612))}
        ctx = patch.object(ev.rpmh, "directory", return_value={"targets": targets})
        ctx.start()
        self.addCleanup(ctx.stop)

    def test_intervals(self):
        report = ev.observe(fixture(), 2, 42, 123)
        self.assertTrue(report["gpu"]["park_restore_reported"])
        self.assertEqual(report["shared"]["inner"]["DDR"], "interval")
        self.assertEqual(report["subsystem"]["adsp"], "invalid")
        self.assertEqual(report["fast"]["restored"]["matched_data"]["MC4"], "0x1")

    def test_windows(self):
        for key, a, b in (("rpmh_fast", "epoch=42", "epoch=7"),
                          ("gpu_sleep_status", "seq=2", "seq=3"),
                          ("sleep_stats_raw", "prepare=123", "prepare=12"),
                          ("sleep_ddr_raw", "synced=0", "synced=1"),
                          ("sleep_ddr_raw", "late=ok", "late=none"),
                          ("sleep_stats_raw", "late=ok", "late=early"),
                          ("sleep_stats_raw", "growth", "growing"),
                          ("rpmh_fast", "10,3", "10,2"), ("rpmh_fast", "50010", "50020"),
                          ("rpmh_fast", "10108", "10109"), ("rpmh_fast", "10,3", "6,3")):
            with self.subTest(key=key, value=b), self.assertRaises(ValueError):
                raw = fixture()
                raw[key] = raw[key].replace(a, b)
                ev.observe(raw, 2, 42, 123)

    def test_late_work(self):
        raw = fixture()
        raw["gpu_sleep_status"] = raw["gpu_sleep_status"].replace("late=0", "late=1")
        self.assertFalse(ev.observe(raw, 2, 42, 123)["gpu"]["park_restore_reported"])

    def test_missing(self):
        report = ev.audit(Path(__file__).parent / "nonexistent-pl387")
        self.assertEqual(report["status"], "incomplete")
        self.assertIsNone(report["confirmed_blocker"])
