# SPDX-License-Identifier: BSD-2-Clause-Patent
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'tools'))
import tb710fu_pl377_report as t


def fixture():
    raw = dict(
        lpm_cycle="v=1 seq=1 depth=3 rpmh=1 ufs=2 wake_s=15 enter=1 ok=1 veto=0 undo=0 blocked=0 osi=0 votes=3 park=0 unpark=0 wake=2 window_ticks=288000000 apss_valid=1 apss_count=1 apss_ticks=287712000 adsp_valid=0 adsp_count=0 adsp_ticks=0",
        sleep_cpu="cpu_sleep: resume ddr=1 restore=1 l3=0 restore=1 seq=1 path=key_thread prepare_ddr=complete prepare_l3=written restore_ddr=complete restore_l3=cached entries=1 cpu_off_failures=0 unarmed=0 reason=1 intid=513",
        sleep_residency="seq=1 status=resume boot_path=psci_inline fallback=none periodic=0 wfi=0 psci_state=0x100c344 attempts=1 powerdowns=0 inline_returns=1 errors=0 last_rc=0 rpmh_hz=19200000 counter_hz=19200000 window_us=16000000",
        sleep_evidence="seq=1 status=resume timing=ok start=10 end=307200010 start_hz=19200000 end_hz=19200000 arm_start=20 arm_ticks=288000000 arm_hz=19200000 requested=0x100c344 context=1 reset_entry=1 spi_armed=1 wake_after_s=15",
        wake_trace="v=2 seq=1 status=restored mode=7 mask=3 entry=1 first=513 first_irq=513 final_irq=513 confirmed=2 polls=0 rejected=0 lid_closed=0",
        wake_routes="v=2 seq=1 gpio_valid=1 gpio66=1 pdc_valid=1 pdc1=c pdc109=1 gic513=2 gic656=0",
        wake_spmi="v=2 seq=1 valid=1 pon_irq=533 pon_ee=0 alarm_irq=536 alarm_ee=0",
        lpm_stats="depth=3 psci=0x100c344 wake_s=0 deep=(att=1 pd=0 inl=1 err=0 rc=0 tickref=0 src=513) delta=(aosd+0 cxsd+0 ddr+0)")
    for k in ("cxsd", "ddr", "aosd"):
        raw["sleep_residency"] += f" {k}=ok {k}_count=0 {k}_ticks=0 {k}_ms=0 {k}_bp=0"
        raw["sleep_evidence"] += f" {k}0=ok,0,0,0,0 {k}1=ok,0,0,0,0"
    return dict(kernel="kernel", session="0"*64, raw=raw)


class Report(unittest.TestCase):
    def test_inline(self):
        r = t.report(fixture())
        self.assertEqual(r["issues"], [])
        self.assertEqual(r["guest"], "psci_inline")
        self.assertEqual(r["firmware"]["apss"]["percent"], 99.9)
        self.assertIsNone(r["firmware"]["adsp"])
        self.assertEqual(r["rpmh"]["cxsd"]["percent"], 0)

    def test_missing_and_stale(self):
        for k in t.NODES:
            item = fixture()
            del item["raw"][k]
            self.assertTrue(t.report(item)["issues"], k)
            if k != "lpm_stats":
                item = fixture()
                item["raw"][k] = item["raw"][k].replace("seq=1", "seq=2")
                self.assertTrue(t.report(item)["issues"], k)

    def test_anomalies(self):
        for old, new in (("veto=0","veto=6"),("undo=0","undo=8"),("pd=0 inl=1","pd=0 inl=0"),
                         ("unpark=0","unpark=-1"),("alarm_ee=0","alarm_ee=1"),
                         ("cxsd_ticks=0","cxsd_ticks=100"),("powerdowns=0","powerdowns=1"),
                         ("final_irq=513","final_irq=27"),("timing=ok","timing=invalid"),
                         ("apss_ticks=287712000","apss_ticks=999999999")):
            x = json.loads(json.dumps(fixture()).replace(old, new))
            self.assertTrue(t.report(x)["issues"], old)

    def test_same_boot(self):
        old = fixture()
        old["raw"].update(lpm_cycle="v=1 seq=0", sleep_cpu="cpu_sleep: init", sleep_residency="seq=0 status=init",
                          sleep_evidence="seq=0 status=init", wake_trace="v=2 seq=0 status=init",
                          wake_routes="v=2 seq=0", wake_spmi="v=2 seq=0",
                          lpm_stats="deep=(att=0 pd=0 inl=0 err=0 rc=0)")
        self.assertFalse(t.report(old)["issues"])
        self.assertFalse(t.report(fixture(), old)["issues"])
        self.assertTrue(t.report(fixture(), dict(old, kernel="changed"))["issues"])
        self.assertTrue(t.report(fixture(), fixture())["issues"])

    def test_reset_and_timer(self):
        def modify(changes):
            raw = json.dumps(fixture())
            for a, b in changes:
                raw = raw.replace(a, b)
            return t.report(json.loads(raw))

        reset = modify([("inline_returns=1", "inline_returns=0"), ("powerdowns=0", "powerdowns=1"),
                        ("pd=0 inl=1", "pd=1 inl=0"), ("psci_inline", "psci_powerdown"),
                        ("reason=1", "reason=4"), ("last_rc=0", "last_rc=na")])
        self.assertFalse(reset["issues"], reset)
        timer = modify([("depth=3", "depth=0"), ("wake=2", "wake=0"), ("psci_inline", "wfi"),
                        ("reason=1 intid=513", "reason=2 intid=27"), ("0x100c344", "0"),
                        ("attempts=1", "attempts=0"), ("inline_returns=1", "inline_returns=0"),
                        ("periodic=0 wfi=0", "periodic=1 wfi=140"), ("att=1", "att=0"),
                        ("inl=1", "inl=0"), ("final_irq=513 confirmed=2", "final_irq=4294967295 confirmed=0")])
        self.assertFalse(timer["issues"], timer)
        self.assertEqual(timer["wake"], "virtual_timer")

    def test_read_only(self):
        def read(args, **kwargs):
            self.assertEqual(args[:2], ["/usr/sbin/sysctl", "-n"])
            self.assertNotIn("=", args[2])
            return args[2]
        with patch.object(subprocess, "check_output", side_effect=read):
            item = t.capture()
            self.assertEqual(sorted(item["raw"]), sorted(t.NODES))
            self.assertNotIn("bootsessionuuid", str(item))


if __name__ == "__main__":
    unittest.main()
