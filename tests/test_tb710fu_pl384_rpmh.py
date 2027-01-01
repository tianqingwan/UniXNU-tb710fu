# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Synthetic PL381 envelopes, no USB, serial port, sysctl or hardware."""
from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "tests")]
import tb710fu_pl384_rpmh as audit
from test_tb710fu_pl378_once import samples

PLAN = ("p0=MC0:50000:0:4700000:16:40000000:63fd4ff5:template "
        "p1=SH0:50004:1:4800000:64:40000000:63e80fa0:template "
        "p2=ACV:50068:12:1:0:40000000:40000000:template")
DB = " db=142 corrupt=16 db_overflow=0"
HEADER = "version=1 seq={} serial={} dropped=0 overflow=0 overlap=0 orphan=0 phase_miss=0 "
BOOT = ("sample=1 source=usb drv=30200 preceding=0 after=0 unstable=0 invalid=0 slots=1 " +
        " ".join("t%d=0/0/1" % i for i in range(7)) + " s0=0:0:0:MC0:50000:600cc253")


def endpoints():
    after, before = samples(cohort=True)
    for sample in (after, before):
        sample["raw"]["lpm_journal"] += " epoch=42"
        sample["missing"] = {}
    after["raw"]["lpm_journal"] += " dispatch=34 inline_at=288000012 reset_at=0 calls=1"
    for seq, item in enumerate((before, after)):
        raw = item["raw"]
        hdr = HEADER.format(seq, 7 if seq else 3)
        raw["rpmh_boot"] = hdr + BOOT
        raw["rpmh_trace"] = hdr + (f"prepare={seq} armed={seq} complete={seq} veto=0 undo=0 "
                                    "unknown_vcd=0 split=0 nonadjacent=0 commit_s=0 commit_w=0 "
                                    "oversize=0 active=0 active_mask=0") + DB + (
            " pre=5 at=5 post=7 n=3 template=3 shared_mask=5 weak_mask=5 normal_delta=7 "
            "groups=3 max_group=1 bcm_sets=1 " + PLAN if seq else
            " pre=0 at=0 post=0 n=0 template=0 shared_mask=0 weak_mask=0 normal_delta=0 "
            "groups=0 max_group=0 bcm_sets=0")
        rows = []

        def add(src, key, n, pre, post, live):
            rows.append(f"v{len(rows)}={src}:{key}:0:{n}:0:0:{pre}:{post}:{live}")

        for key, value in (("ACV:50068", "1/60000001/delay"), ("MC0:50000", "2/600cc253/delay"),
                           ("?:44500", "1/4b0/delay")):
            a = value if seq else "-"
            add("usb", key, 1, a, a, value)
        keys = ("SH0:50004", "MC0:50000", "ACV:50068")
        for key in keys:
            add("cpu", key, 3 if seq else 1, "4/60000002/irq_idle" if seq else "-",
                "7/60000004/irq_idle" if seq else "-", f"{7 if seq else 3}/60000004/irq_idle")
        if seq:
            value = "5/40000000/irq_idle"
            for key in keys:
                add("park", key, 1, value, value, value)
            value = "6/60000002/irq_idle"
            for key in keys:
                add("restore", key, 1, "-", value, value)
        raw["rpmh_votes"] = hdr + f"rows={len(rows)} pre={5*seq} post={7*seq} " + " ".join(rows)
    return before, after


class Audit(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name)
        self.before, self.after = endpoints()
        self.raw = self.after["raw"]

    def report(self):
        for name, item in (("before", self.before), ("after", self.after)):
            obj = dict(schema=381, kind=name, run="1" * 32, item=item)
            (self.folder / (name + ".json")).write_text(json.dumps(audit.evidence.seal(obj)), "utf8")
        return audit.audit(self.folder)

    def test_paired(self):
        result = self.report()
        self.assertEqual(result["status"], "audited", result)
        self.assertEqual(result["calculated"]["weak_mask"], 5)
        self.assertEqual(result["calculated"]["normal_delta"], 7)
        self.assertEqual(result["cmd_db"]["corrupt"], 16)
        self.assertEqual(len(result["unknown_rows"]), 1)
        self.assertEqual(result["boot_candidates"]["enabled_count"], 0)
        self.assertTrue(result["plan"][0]["owners"][0]["historical"])
        self.assertFalse(result["plan"][0]["owners"][1]["historical"])
        self.assertIn("no_proof_of_tcs_execution", result["limits"])
        self.assertEqual(result["summary"]["cpu_tickets"], {"pre_normal": 4, "park": 5, "restore": 6})
        self.assertEqual(result["summary"]["historical_shared"][0]["ticket_gap_to_prepare"], 3)
        self.assertIsNone(result["summary"]["merged_demand"])
        self.assertIsNone(result["summary"]["tcs_executed"])

    def test_active_source_and_weak_receipt_semantics(self):
        trace = self.raw["rpmh_trace"].replace("active=0 active_mask=0", "active=1 active_mask=1")
        self.raw["rpmh_trace"] = trace.replace("template=3", "template=2").replace(
            "63fd4ff5:template", "600cc253:active")
        report = self.report()
        self.assertEqual(report["status"], "audited", report)
        self.assertEqual(report["summary"]["templates"], 2)
        self.assertEqual(report["calculated"]["normal_delta"], 7)
        self.raw["rpmh_trace"] = self.raw["rpmh_trace"].replace("600cc253:active", "40000000:active")
        self.assertIn("invalid_active_payload", self.report()["issues"])

    def test_stale_park_new_period(self):
        self.raw["rpmh_trace"] = self.raw["rpmh_trace"].replace("pre=5", "pre=4")
        self.raw["rpmh_votes"] = self.raw["rpmh_votes"].replace("pre=5", "pre=4")
        self.assertNotEqual(self.report()["status"], "audited")
        self.before, self.after = endpoints()
        for key in ("rpmh_trace", "rpmh_boot", "rpmh_votes"):
            raw = self.before["raw"]
            raw[key] = raw[key].replace("serial=3", "serial=6")
        self.assertNotEqual(self.report()["status"], "audited")

    def test_baseline_terminal_fields(self):
        raw = self.before["raw"]
        for key in ("veto", "undo", "prepare", "complete"):
            text = raw["rpmh_trace"]
            raw["rpmh_trace"] = text.replace(key + "=0 ", "")
            self.assertNotEqual(self.report()["status"], "audited")
            raw["rpmh_trace"] = text

    def test_baseline_catalog_and_boot_stability(self):
        for raw in (self.before["raw"], self.raw):
            raw["rpmh_trace"] = raw["rpmh_trace"].replace("db=142", "db=0")
        self.assertIn("catalog_missing_or_overflow", self.report()["issues"])
        self.raw["rpmh_boot"] = self.raw["rpmh_boot"].replace("t0=0/0/1", "t0=0/1/1")
        self.assertIn("first snapshot changed", self.report()["issues"])

    def test_incomplete_capture_and_different_epoch(self):
        self.raw["lpm_journal"] = self.raw["lpm_journal"].replace("epoch=42", "epoch=43")
        self.assertIn("PM identity_conflict", self.report()["issues"])
        self.raw["lpm_journal"] = self.raw["lpm_journal"].replace("epoch=43", "epoch=42").replace(
            "stage=6", "stage=8")
        self.assertIn("PM recovery_fault", self.report()["issues"])

    def test_after_activity_is_not_a_frozen_vote(self):
        self.raw["rpmh_votes"] = self.raw["rpmh_votes"].replace("serial=7", "serial=8").replace(
            "7/60000004/irq_idle:7/60000004/irq_idle", "7/60000004/irq_idle:8/60000009/irq_idle")
        self.raw["rpmh_boot"] = self.raw["rpmh_boot"].replace("serial=7", "serial=8")
        out = self.report()
        self.assertEqual(out["status"], "audited", out)
        self.assertEqual(out["plan"][0]["owners"][1]["post"]["ticket"], 7)
        self.assertIn("live_serial_changed_between_reads", out["notes"])

    def test_inconsistent_or_incomplete(self):
        for group, old, new in (
                ("trace", "pre=5", "pre=6"), ("trace", "at=5", "at=8"),
                ("votes", "post=7", "post=6"), ("votes", "serial=7", "serial=6"),
                ("trace", "veto=0", "veto=1"), ("trace", "seq=1", "seq=0"),
                ("trace", "shared_mask=5", "shared_mask=0"), ("trace", "weak_mask=5", "weak_mask=7"),
                ("trace", "commit_s=0", "commit_s=1"), ("trace", "groups=3", "groups=2"),
                ("trace", "db=142", "db=141"), ("trace", "p2=", "p3="), ("trace", PLAN, ""),
                ("trace", "4700000", "0"), ("trace", "63fd4ff5", "63fd4ff4"),
                ("trace", "50004:1", "50000:1"), ("trace", "active=0", "active=1"),
                ("trace", "p0=MC0", "p0=?"), ("trace", "template=3", "template=3 template=3"),
                ("votes", "rows=12", "rows=11"), ("votes", "v2=", "v1="),
                ("votes", "2/600cc253/delay", "2/600cc252/delay"),
                ("votes", "4/60000002/irq_idle", "4/60000003/irq_idle"),
                ("votes", "5/40000000/irq_idle", "5/60000001/irq_idle"),
                ("votes", "5/40000000/irq_idle", "5/40000000/pending"),
                ("votes", "6/60000002/irq_idle", "5/60000002/irq_idle"),
                ("votes", "6/60000002/irq_idle", "6/60000002/timeout"),
                ("votes", "6/60000002/irq_idle", "6/60000002/irq_bit"),
                ("votes", "6/60000002/irq_idle", "8/60000002/irq_idle"),
                ("votes", "v11=restore", "v11=wcn"), ("boot", "s0=0:0:0", "s0=0:0:1"),
                ("boot", "s0=0:0:0", "s0=0:1:0"), ("boot", "seq=1", "seq=0")):
            with self.subTest(old=old, new=new):
                key = "rpmh_" + group
                original = self.raw[key]
                self.assertIn(old, original)
                self.raw[key] = original.replace(old, new)
                self.assertNotEqual(self.report()["status"], "audited")
                self.raw[key] = original

    def test_wrong_identity_or_missing_raw(self):
        for k in ("session", "kernel"):
            with patch.dict(self.after, {k: "0"*64}):
                self.assertNotEqual(self.report()["status"], "audited")
        for k in ("rpmh_votes", "rpmh_trace", "rpmh_boot", "lpm_cycle", "lpm_journal"):
            value = self.raw.pop(k)
            self.assertNotEqual(self.report()["status"], "audited")
            self.raw[k] = value

    def test_loss_and_db_overflow(self):
        for key in audit.LOSS:
            self.before, self.after = endpoints()
            for k in ("rpmh_votes", "rpmh_trace", "rpmh_boot"):
                raw = self.after["raw"]
                raw[k] = raw[k].replace(key+"=0 ", key+"=1 ", 1)
            self.assertIn("ledger_loss", self.report()["issues"])
        self.before, self.after = endpoints()
        for v in (self.before, self.after):
            raw = v["raw"]
            raw["rpmh_trace"] = raw["rpmh_trace"].replace("db_overflow=0", "db_overflow=1")
        self.assertIn("catalog_missing_or_overflow", self.report()["issues"])

    def test_vcd_groups_and_placement(self):
        plan = [dict(addr=0x50000 + 4*i, vcd=0 if i != 1 else 3, source="template",
                     sleep=audit.COMMIT, wake=audit.COMMIT) for i in range(18)]
        x = audit.recompute(plan, {})
        self.assertEqual((x["groups"], x["max_group"], x["oversize"]), (2, 17, 1))
        self.assertEqual(x["nonadjacent"], (1 << 18) - 3)
        self.assertEqual(x["split"], x["nonadjacent"])
        self.assertEqual(x["commit_s"], (1 << 17) - 3)
        self.assertEqual(x["commit_w"], x["commit_s"])
        plan[0]["vcd"] = 256
        self.assertEqual(audit.recompute(plan, {})["unknown_vcd"], 1)

    def test_run_hash_and_read_only_cli(self):
        self.report()
        old = {p: p.read_bytes() for p in self.folder.iterdir()}
        out = StringIO()
        with patch.object(sys, "argv", ["audit", str(self.folder)]), redirect_stdout(out):
            self.assertEqual(audit.main(), 0)
        self.assertEqual(json.loads(out.getvalue())["status"], "audited")
        self.assertEqual({p: p.read_bytes() for p in self.folder.iterdir()}, old)
        f = self.folder/"after.json"
        bad = json.loads(f.read_text())["data"]
        bad["run"] = "a"*32
        f.write_text(json.dumps(audit.evidence.seal(bad)))
        self.assertEqual(audit.audit(self.folder)["status"], "incomplete")
        f.write_text(json.dumps(dict(data=bad, sha256="0"*64)))
        self.assertEqual(audit.audit(self.folder)["status"], "invalid")
        f.write_text('{"data":1,"data":2}')
        self.assertEqual(audit.audit(self.folder)["status"], "invalid")
        f.unlink()
        self.assertEqual(audit.audit(self.folder)["status"], "incomplete")


if __name__ == "__main__":
    unittest.main()
