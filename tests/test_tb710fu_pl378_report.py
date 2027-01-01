# SPDX-License-Identifier: BSD-2-Clause-Patent
"""PL378 read-only collection and offline evidence tests. No hardware access."""
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/"tools"), str(ROOT/"tests")]
from test_tb710fu_pl377_report import fixture
import tb710fu_pl378_report as t

UUID = "A6A614E3-1EC7-3254-8F14-84021FEC73B0"
BOOT = "9CC45EBA-215B-4FA6-B19E-9FD74A6A4CD0"
SCAN = ("sus dcs28=1 sc=1 (stop m=3 st=0/0 df=0/0) | "
        "res dcs29=1 sc=1 (res m=3 st=1/1 df=2/2) seq=8 "
        "prepared=1 ready=1 faults=4 tries=2 ack28=3 ack29=3")


def alter(snapshot, pairs):
    text = json.dumps(snapshot)
    for a, b in pairs:
        if a not in text:
            raise ValueError(a)
        text = text.replace(a, b)
    return json.loads(text)


def inputs():
    after = fixture()
    after.update(kernel=UUID, session="a"*64)
    r = after["raw"]
    r["sleep_cpu"] += " asleep_ms=15000"
    r["lpm_stats"] += " alm=536/0/0 "
    r.update(sleep_scanout=SCAN,
             standby_status="v=1 ready=1 will=1 entries=1 restores=1 powered=1 phase=5 setup_err=0 cancel=0 reason=1 off=0",
             touch_status="seq=69 frames=11000 delivered=2 hid_failures=0",
             panel_status="direct=213 retired=210 mapfail=0",
             sleep_drain="ms=15000 cdc=2 soc=95->94 mv=4120->4110 ma=-20->-23 ext=0->0",
             power="source=battery pct=94 utc=22000")
    before = dict(kernel=UUID, session=after["session"], raw=dict(
        lpm_cycle="v=1 seq=0 depth=0 veto=0 undo=0 blocked=0 enter=0",
        sleep_cpu="cpu_sleep: init", sleep_residency="seq=0 status=init rpmh=mapped",
        sleep_evidence="seq=0 status=init", wake_trace="v=2 seq=0 status=init",
        wake_routes="v=2 seq=0", wake_spmi="v=2 seq=0",
        lpm_stats="deep=(att=0 pd=0 inl=0 err=0 rc=0)",
        sleep_scanout=SCAN.replace("seq=8", "seq=7"),
        standby_status="v=1 will=0 entries=0 restores=0 powered=0 cancel=0",
        touch_status="seq=68 frames=10996 delivered=0 hid_failures=0",
        panel_status="direct=200 retired=200 mapfail=0", sleep_drain="none",
        power="source=battery pct=95 utc=1000"))
    return after, before


class Evidence(unittest.TestCase):
    def test_old_snapshot(self):
        a, b = inputs()
        for item in (a, b):
            item["raw"] = {k: item["raw"][k] for k in t.CORE}
        self.assertEqual(t.report(b)["issues"], [])
        self.assertEqual(t.report(a, b)["issues"], [])
        self.assertIsNone(t.report(a)["reset"])
        self.assertIsNone(t.report(a)["battery"])

    def test_inline(self):
        r = t.report(*inputs(), expected_kernel=UUID)
        self.assertFalse(r["issues"])
        self.assertEqual(r["guest"], "psci_inline")
        self.assertIs(r["reset"], False)
        self.assertIs(r["rtc"], True)
        self.assertEqual(r["firmware"]["apss"]["percent"], 99.9)
        self.assertIsNone(r["firmware"]["adsp"])
        self.assertEqual(r["rpmh"]["ddr"]["count"], 0)
        self.assertEqual(r["recovery"]["scanout"]["driver"], "ready")
        self.assertEqual(r["recovery"]["scanout"]["faults"], 4)
        self.assertEqual(r["recovery"]["touch"]["delivered"], 2)
        self.assertEqual(r["battery"], dict(ms=15000, start_percent=95, end_percent=94, change_pp=-1))

    def test_reset_without_sources_or_pixels(self):
        a, b = inputs()
        a = alter(a, [("powerdowns=0", "powerdowns=1"), ("inline_returns=1", "inline_returns=0"),
                      ("pd=0 inl=1", "pd=1 inl=0"), ("psci_inline", "psci_powerdown"),
                      ("last_rc=0", "last_rc=na"), ("reason=1", "reason=4"),
                      ("prepared=1 ready=1", "prepared=1 ready=2"), ("undo=0", "undo=4")])
        del a["raw"]["wake_trace"]
        r = t.report(a, b)
        self.assertTrue(r["issues"])
        self.assertIs(r["reset"], True)
        self.assertIsNone(r["rtc"])
        self.assertEqual(r["firmware"]["apss"]["count"], 1)
        self.assertEqual(r["rpmh"]["cxsd"]["ms"], 0)
        self.assertEqual(r["recovery"]["scanout"]["driver"], "failed")
        self.assertEqual(r["recovery"]["pm"], "failed")

    def test_identity(self):
        a, b = inputs()
        for bad in (dict(a, kernel=BOOT), dict(a, session="b"*64), dict(a, session="junk"),
                    dict(a, kernel="invalid"), alter(a, [("seq=1 ","seq=2 ")])):
            r = t.report(bad, b)
            self.assertTrue(r["issues"])
            self.assertFalse(r["paired"])
            self.assertIsNone(r["firmware"]["apss"])
        self.assertTrue(t.report(a, b, expected_kernel=BOOT)["issues"])

    def test_separate_windows(self):
        a, b = inputs()
        for err in (("arm_ticks=288000000","arm_ticks=0"), ("arm_hz=19200000","arm_hz=1"),
                    ("window_us=16000000","window_us=2")):
            r = t.report(alter(a, [err]), b)
            self.assertTrue(r["issues"])
            self.assertIsNone(r["firmware"]["apss"])
            self.assertIsNone(r["rpmh"]["ddr"])
        for err in (("window_ticks=288000000","window_ticks=300000000"),
                    ("apss_ticks=287712000","apss_ticks=299999999")):
            r = t.report(alter(a, [err]), b)
            self.assertTrue(r["issues"])
            self.assertIsNone(r["firmware"]["apss"])
            self.assertEqual(r["rpmh"]["ddr"]["ms"], 0)
        for err in (("cxsd_ticks=0", "cxsd_ticks=1"), ("cxsd_count=0", "cxsd_count=1")):
            r = t.report(alter(a, [err]), b)
            self.assertTrue(r["issues"])
            self.assertEqual(r["firmware"]["apss"]["count"], 1)
            self.assertIsNone(r["rpmh"]["cxsd"])
            self.assertEqual(r["rpmh"]["ddr"]["count"], 0)

    def test_sequence(self):
        for key in t.CORE[:-1]:
            a, b = inputs()
            a["raw"][key] = a["raw"][key].replace("seq=1", "seq=0")
            self.assertTrue(t.report(a, b)["issues"], key)
        a, b = inputs()
        r = t.report(a, alter(b, [("att=0", "att=1")]))
        self.assertTrue(r["issues"])
        self.assertIsNone(r["reset"])
        self.assertEqual(r["firmware"]["apss"]["count"], 1)

    def test_timer(self):
        a, b = inputs()
        a = alter(a, [("depth=3", "depth=0"), ("wake=2", "wake=0"), ("psci_inline", "wfi"),
                      ("reason=1 intid=513", "reason=2 intid=27"), ("cancel=0 reason=1", "cancel=0 reason=2"),
                      ("0x100c344", "0"),
                      ("attempts=1", "attempts=0"), ("inline_returns=1", "inline_returns=0"),
                      ("periodic=0 wfi=0", "periodic=1 wfi=140"), ("att=1", "att=0"),
                      ("inl=1", "inl=0"), ("final_irq=513 confirmed=2", "final_irq=4294967295 confirmed=0")])
        r = t.report(a, b)
        self.assertFalse(r["issues"])
        self.assertEqual(r["wake"], "virtual_timer")
        self.assertIs(r["rtc"], False)

    def test_wrong_rtc(self):
        a, b = inputs()
        for err in (("alm=536/0/0","alm=535/0/0"), ("gic513=2","gic513=0"),
                    ("alm=536/0/0", ""), ("alm=536/0/0", "alm=536/0/0 alm=999/0/0"),
                    ("alarm_irq=536", "alarm_irq=1234"), ("pon_irq=533", "pon_irq=536"),
                    ("pon_ee=0", "pon_ee=1"), ("pdc1=c","pdc1=0"), ("pdc1=c","pdc1=4"),
                    ("pdc1=c", "pdc1=ffffffff"), ("gic513=2","gic513=3"),
                    ("wake_after_s=15","wake_after_s=0"), ("confirmed=2","confirmed=0")):
            r = t.report(alter(a, [err]), b)
            self.assertTrue(r["issues"])
            self.assertIsNone(r["rtc"])
            self.assertEqual(r["firmware"]["apss"]["count"], 1)

    def test_battery_requires_powered_edge(self):
        a, b = inputs()
        for err in (("ext=0->0","ext=0->1"), ("source=battery","source=ac"),
                    ("powered=1","powered=0"), ("utc=22000","utc=2000"),
                    ("ms=15000 cdc","ms=25000 cdc"), ("mv=4120","mv=0")):
            r = t.report(alter(a, [err]), b)
            self.assertIsNone(r["battery"], err)
            self.assertEqual(r["guest"], "psci_inline")

    def test_veto_and_independent_journal(self):
        a, b = inputs()
        a["raw"]["lpm_journal"] = "seq=1 stage=6 apss_valid=1 apss_count=2 apss_ticks=1"
        a["raw"]["lpm_trial"] = "requested=300015"
        for i, name in enumerate(("display", "lid", "context", "expired"), 12):
            r = t.report(alter(a, [("veto=0", f"veto={i}")]), b)
            self.assertEqual(r["veto"], name)
            self.assertTrue(r["issues"])
            self.assertEqual(r["firmware"]["apss"]["count"], 1)
        del a["raw"]["lpm_cycle"]
        self.assertIsNone(t.report(a, b)["firmware"]["apss"])

    def test_participation(self):
        a, b = inputs()
        a["raw"]["lpm_journal"] = (
            "seq=1 stage=6 depth=3 steps=63 allowed=188 veto=0 "
            "prepared=31 required=3071 ready=3071 known=3 awake=1 "
            "apss_valid=1 apss_ticks=600 apss_count=2")
        r = t.report(a, b)
        self.assertFalse(r["issues"])
        x = r["cohort"]
        self.assertTrue(x["admitted"])
        self.assertEqual(x["smem"], {"wpss": "awake", "adsp": "asleep", "soccp": "unknown"})
        self.assertEqual(x["prepared"], list(t.GATES[:5]))
        self.assertEqual(x["unconfirmed"], [])
        self.assertIsNone(x["blocker"])
        self.assertNotIn("AdspRest", x["required"])
        for mask, failed in ((1, ["display"]), (2, ["audio"]), (3, ["display", "audio"]), (4, ["wifi"]), (7, ["display", "audio", "wifi"])):
            damaged = alter(a, [("prepared=31", f"prepared=31 fault={mask}")])
            decoded = t.report(damaged, b)
            self.assertTrue(decoded["issues"])
            self.assertEqual(decoded["cohort"]["restore_faults"], failed)
            self.assertEqual(decoded["firmware"]["apss"], r["firmware"]["apss"])
        self.assertEqual(r["firmware"]["apss"]["count"], 1)
        self.assertIsNone(r["firmware"]["adsp"])
        for change in (("required=3071", "required=0"), ("ready=3071", "ready=1023"),
                       ("ready=3071", "ready=4096"), ("known=3", "known=2"),
                       ("prepared=31", "prepared=63"), ("required=3071", "bad=0"),
                       ("required=3071", "required=31"), ("known=3", "known=19"),
                       ("prepared=31", "prepared=15")):
            res = t.report(alter(a, [change]), b)
            self.assertTrue(res["issues"], change)
            self.assertEqual(res["firmware"], r["firmware"])
        for change in (("stage=6", "stage=4"), ("seq=1 stage=6", "seq=2 stage=6")):
            res = t.report(alter(a, [change]), b)
            self.assertIsNone(res["cohort"])
            self.assertEqual(res["firmware"], r["firmware"])

    def test_first_gate_veto(self):
        a, b = inputs()
        a["raw"]["lpm_journal"] = (
            "seq=1 stage=6 depth=3 steps=59 allowed=0 veto=0 "
            "prepared=3 required=4095 ready=3 known=0 awake=0")
        for code, name, blocker in ((16, "gpu", "GpuParked"), (17, "audio", "AudioParked"),
                                    (18, "adsp", "AdspRest"), (19, "cohort", "cohort"), (20, "wifi", "WifiEndpoint")):
            r = t.report(alter(a, [("veto=0", f"veto={code}")]), b)
            x = r["cohort"]
            self.assertEqual(r["veto"], name)
            self.assertEqual(x["blocker"], blocker)
            self.assertFalse(x["admitted"])
            self.assertIn("TcsWritten", x["unconfirmed"])
            self.assertEqual(x["drivers_unprepared"], ["GpuParked", "AudioParked", "CpuVoted"])
            self.assertEqual(set(x["smem"].values()), {"unknown"})
            self.assertFalse(any("admitted" in e for e in r["issues"]))

    def test_capture_changed_cycle_and_boot(self):
        a, _ = inputs()
        for late in (("other cycle", UUID), (a["raw"]["lpm_cycle"], BOOT)):
            cycles = iter((a["raw"]["lpm_cycle"], late[0]))
            uuids = iter((UUID, late[1]))
            def read(key):
                if key == "kern.uuid":
                    return next(uuids)
                if key == "kern.bootsessionuuid":
                    return BOOT
                if key.endswith("lpm_cycle"):
                    return next(cycles)
                return "present"
            with patch.object(t, "read", side_effect=read), patch.object(t, "power", return_value="none"):
                with self.assertRaises(ValueError):
                    t.capture()

    def test_capture_privacy_and_partial(self):
        a, _ = inputs()

        def mock(args, **kw):
            if args[0] == "/usr/bin/pmset":
                self.assertEqual(args[1:], ["-g", "batt"])
                return "Now drawing from 'Battery Power'\n\t-Secret-Name (id=4321) 94%; discharging"
            self.assertEqual(args[:2], ["/usr/sbin/sysctl","-n"])
            key = args[2]
            self.assertNotIn("=", key)
            if key in ("kern.uuid", "kern.bootsessionuuid"):
                return UUID if key == "kern.uuid" else BOOT
            suffix = key.split("tb710fu_")[1]
            self.assertEqual(key.split(".")[0], "hw" if suffix == "panel_status" else "kern")
            if suffix in ("sleep_scanout", "lpm_trial", "lpm_journal"):
                raise subprocess.CalledProcessError(1, args)
            return a["raw"][suffix]
        with patch.object(subprocess, "check_output", side_effect=mock):
            snap = t.capture()
        self.assertEqual(len(snap["missing"]), 3)
        self.assertNotIn("Secret", str(snap))
        self.assertNotIn("id=4321", str(snap))
        self.assertNotIn(BOOT, str(snap))
        self.assertIn("source=battery pct=94", snap["raw"]["power"])
        self.assertEqual(t.report(snap)["firmware"]["apss"]["count"], 1)


if __name__ == "__main__":
    unittest.main()
