# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Exercise the offline RSC checker with sealed records. Never access a device."""
from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "tests")]
import tb710fu_pl386_rpmh as audit
from test_tb710fu_pl385_rpmh import fixture, replace, wifi_failure


BASE = ("rsc_v=1 rsc_snap=0 rsc_a0=0 rsc_a1=0 rsc_a2=0 rsc_seen=0 rsc_clear=0 "
        "rsc_en0=0 rsc_en1=0 rsc_en2=0 rsc_en3=0 rsc_wait0=0 rsc_wait1=0 rsc_wait2=0 "
        "rsc_wait3=0 rsc_payload=0 rsc_armed=0 rsc_unwind=0 rsc_restored=0")
E3 = replace(BASE, rsc_snap=1, rsc_en0=7, rsc_en2=7, rsc_wait2=7, rsc_payload=3,
             rsc_armed=2, rsc_unwind=1, rsc_restored=15)


def samples(source=None, **values):
    before, after = source or fixture()
    before["raw"]["lpm_journal"] += " " + BASE
    after["raw"]["lpm_journal"] += " " + replace(E3, **values)
    return before, after


def run(*pairs, cli=False):
    def load(path, name):
        idx = int(path.name)
        item = pairs[idx][int(name == "after")]
        return audit.evidence.seal(dict(schema=381, run="%032x" % (idx + 1), kind=name, item=item))
    paths = [str(i) for i in range(len(pairs))]
    with patch.object(audit.evidence.once, "load", side_effect=load):
        if not cli:
            return audit.audit(paths)
        output = StringIO()
        with patch.object(sys, "argv", ["audit", *paths]), redirect_stdout(output):
            result = audit.main()
        return result, json.loads(output.getvalue())


class Verify(unittest.TestCase):
    def test_no_active(self):
        code, report = run(samples(), cli=True)
        self.assertEqual(code, 0, report)
        row, = report["rounds"]
        self.assertEqual(row["rsc"]["enabled_slots"], 0)
        self.assertEqual(row["rsc"]["enable"], [7, 0, 7, 0])
        self.assertEqual(row["rsc"]["wait"], [0, 0, 7, 0])
        self.assertEqual(row["plan"][0]["active_observation"], "no_matching_enabled_write")
        self.assertTrue(row["plan"][0]["normal"]["usb"]["historical"])
        self.assertEqual(row["plan"][0]["normal"]["usb"]["receipt"], "delay")
        self.assertIsNone(row["tcs_execution_ack"])
        self.assertIsNone(row["merged_hardware_vote"])
        self.assertIsNone(report["confirmed_blocker"])
        self.assertIsNone(report["power_change"])

    def test_historical_has_no_registers(self):
        code, report = run(fixture(), cli=True)
        self.assertEqual(code, 1)
        self.assertEqual(report["coverage"], {"not_recorded": 1})
        self.assertIsNone(report["rounds"][0]["plan"][0]["active_observation"])

    def test_wrong_layout_or_stale(self):
        for changes in ({"rsc_v": 2}, {"rsc_v": "0x1"}, {"rsc_a0": -1}, {"rsc_snap": 0},
                        {"rsc_wait1": 1}, {"rsc_en3": 1}, {"rsc_en0": 3}, {"rsc_wait2": 0},
                        {"rsc_unwind": 0}, {"rsc_unwind": 3}, {"rsc_restored": 7},
                        {"rsc_payload": 1}, {"rsc_armed": 3}, {"rsc_clear": 8},
                        {"rsc_clear": 2}, {"rsc_a0": 65536}, {"rsc_a0": 1, "rsc_seen": 1},
                        {"rsc_a0": 1, "rsc_clear": 3}):
            self.assertEqual(run(samples(**changes))["status"], "incomplete", changes)
        for suffix in (" rsc_v=1", " rsc_reserved=0"):
            pair = samples()
            pair[1]["raw"]["lpm_journal"] += suffix
            self.assertEqual(run(pair)["status"], "incomplete")
        for replacement in ("", " " + replace(BASE, rsc_a0=1), " " + BASE.split(" rsc_seen")[0]):
            pair = samples()
            raw = pair[0]["raw"]
            raw["lpm_journal"] = raw["lpm_journal"].replace(" " + BASE, replacement)
            self.assertEqual(run(pair)["status"], "incomplete")

    def test_active_clear_and_other(self):
        pair = samples(rsc_seen=1, rsc_clear=2, rsc_a0=3, rsc_a2=32768, rsc_unwind=2)
        raw = pair[1]["raw"]
        raw["rpmh_trace"] = replace(raw["rpmh_trace"], template=2, active=1, active_mask=1).replace(
            "63fd4ff5:template", "600cc253:active")
        report = run(pair)
        self.assertEqual(report["status"], "verified", report)
        row, = report["rounds"]
        self.assertEqual(row["rsc"]["unmatched_or_duplicate_slots"], 1)
        self.assertEqual(row["rsc"]["unwind_attempts"], 2)
        self.assertEqual([p["active_observation"] for p in row["plan"]],
                         ["matched", "clear_only", "no_matching_enabled_write"])
        raw["lpm_journal"] = replace(raw["lpm_journal"], rsc_clear=1)
        self.assertEqual(run(pair)["status"], "incomplete")

    def test_boundary_16_and_32(self):
        j = dict(ready="2048", required="2048", calls="2", checks="2", att="2", undo="0")
        for length, second in ((16, 0), (17, 1), (32, 65535)):
            record = replace(E3, rsc_payload=4, rsc_armed=3, rsc_en0=65535, rsc_en2=65535,
                             rsc_en1=second, rsc_en3=second, rsc_wait2=65535, rsc_wait3=second)
            hw = audit.registers(dict(lpm_journal=record))
            result = audit.hardware(j, hw, dict(plan=[dict(addr=0x50000)] * length,
                                                calculated=dict(active_mask=0)))
            self.assertEqual(result["status"], "readback_verified")

    def test_integrity(self):
        for key, changes in (("lpm_journal", dict(apss_ticks=1)), ("lpm_journal", dict(ddr_ticks=9)),
                             ("rpmh_trace", dict(shared_mask=1)), ("rpmh_votes", dict(seq=0))):
            pair = samples()
            raw = pair[1]["raw"]
            raw[key] = replace(raw[key], **changes)
            code, report = run(pair, cli=True)
            self.assertEqual(code, 2, key)
            self.assertFalse(report["physical_groups"])
        self.assertEqual(run(samples(), samples())["status"], "incomplete")

    def test_veto(self):
        pair = samples(wifi_failure())
        self.assertEqual(run(pair)["status"], "incomplete")
        raw = pair[1]["raw"]
        raw["lpm_journal"] = raw["lpm_journal"].replace(E3, BASE)
        result = run(pair)
        self.assertEqual(result["status"], "limited", result)
        self.assertEqual(result["coverage"], {"no_sleep_table": 1})
        self.assertFalse(result["physical_groups"])
        self.assertEqual(result["rounds"][0]["sources_updated"], ["cpu", "park", "restore"])

    def test_worker_direction(self):
        pair = samples()
        raw = pair[1]["raw"]
        raw["wifi_sleep_status"] += (" armed=0 pre=0 off=1 on=1 enter_err=0 detail=0 exit_err=0 exit_detail=0"
                                     " boot_pre=1 boot_err=0 boot_detail=0")
        self.assertEqual(run(pair)["status"], "verified")
        raw["wifi_sleep_status"] = replace(raw["wifi_sleep_status"], exit_err=7)
        self.assertEqual(run(pair)["status"], "incomplete")

    @unittest.skipUnless(os.environ.get("PL385_CAPTURE_ROOT"), "local sealed captures not supplied")
    def test_captured_default_and_wifi(self):
        root = Path(os.environ["PL385_CAPTURE_ROOT"])
        run_dir = root / "PL385-FSR-开盖睡眠取证-20270102-0009"
        paths = [run_dir / name for name in ("default", "wifi")]
        report = audit.audit(paths)
        self.assertEqual(report["coverage"], {"not_recorded": 2}, report)
        a, b = report["rounds"]
        self.assertEqual([a["wifi_mode"], b["wifi_mode"]], [0, 2])
        self.assertEqual(b["wifi_diagnostics"]["pre"], 1)
        self.assertEqual([x["domains"]["masked"]["apss"]["ticks"] for x in (a, b)],
                         [97717436, 65436331])
        self.assertTrue(all(x["domains"]["pattern"] == "apss_positive_soc_flat" for x in (a, b)))
        self.assertEqual([x["requests"]["post"] for x in (a, b)], [4206, 5789])
        self.assertEqual(b["requests"]["live"], 5795)
        self.assertEqual([r["source"] for r in b["requests"]["changed_rows"] if r["updated_after_post"]],
                         ["cpu"] * 3)
        self.assertEqual(audit.audit(paths[::-1])["status"], "incomplete")


if __name__ == "__main__":
    unittest.main()
