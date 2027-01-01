# SPDX-License-Identifier: BSD-2-Clause-Patent
"""PL382 journal replay with a synthetic identity. No sysctls or device calls."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/"tools"), str(ROOT/"tests")]
import tb710fu_pl378_once as t
from test_tb710fu_pl378_once import samples

# Field order and zero state from PL382's observer/before and unexpected.
# Only the volatile boot token is substituted. Keep it above 2**53.
EPOCH = "9381175895234123457"
INITIAL = (
    "seq=0 stage=0 steps=0 requested=0 depth=0 veto=0 undo=0 poison=0 wake=0 prepare=0 entry=0 "
    "allowed=0 returned=0 restored=0 finished=0 cancel=0 window_ticks=0 att=0 pd=0 inl=0 err=0 "
    "rc=0 fault=0 open=1 prepared=0 required=0 ready=0 known=0 awake=0 guard=1 arm_done=0 "
    "armed_rc=0 rtc_start=0 rtc_now=0 rtc_goal=0 checks=0 reject=0 failed_at=0 hcs=0 parked=0 "
    "gated=0 irq_bits=0 epoch="+EPOCH+" dispatch=0 inline_at=0 reset_at=0 calls=0 ufs_mode=0 "
    "ufs_park=0 ufs_unpark=0 ufs_step=0 ufs_lane=0 ufs_reg=0 ufs_value=0 ufs_expected=0 "
    "ufs_mask=0 ufs_exits=0 ufs_state=0 apss_valid=0 apss_count=0 apss_ticks=0 adsp_valid=0 "
    "adsp_count=0 adsp_ticks=0 cxsd_valid=0 cxsd_count=0 cxsd_ticks=0 ddr_valid=0 ddr_count=0 "
    "ddr_ticks=0 aosd_valid=0 aosd_count=0 aosd_ticks=0")
DISPLAY = INITIAL.replace(" fault=0 ", " fault=1 ")


class Observer383(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.out = Path(td.name)
        self.end, self.start = samples(cohort=True)
        self.start["raw"][t.JOURNAL] = INITIAL
        self.end["raw"][t.JOURNAL] += " epoch="+EPOCH
        self.done = self.end["raw"][t.JOURNAL]
        self.failed = self.done.replace("stage=6", "stage=8").replace("undo=0", "undo=4")
        self.boot = self.start["kernel"], self.start["session"]

    def replay(self, *rows, identity=None, initial=None, capture=None):
        rows = iter([initial or self.start["raw"][t.JOURNAL], *rows])

        def read(key):
            return next(rows) if key == t.JOURNAL else self.end["raw"][key]

        with patch.object(t.r, "identity", return_value=identity or self.boot), \
             patch.object(t.r, "capture", side_effect=capture or AssertionError), \
             patch.object(t.time, "sleep"), patch.object(t.sp, "run", side_effect=AssertionError), \
             patch.object(t, "save", wraps=t.save) as saved:
            t.observe(self.out, self.start, read)
            return [a.args[1] for a in saved.call_args_list]

    def test_actual_display_edge_does_not_hide_storage_failure(self):
        stages = self.replay(*([DISPLAY]*160), INITIAL, DISPLAY, self.failed)
        self.assertEqual(stages, ["ready", "journal-8", "core-8"])
        self.assertEqual(t.load(self.out, "journal-8")["display_before"]["journal"], DISPLAY)
        self.assertEqual(t.load(self.out, "core-8")["raw"][t.JOURNAL], self.failed)

    def test_first_stage_and_arm_refresh(self):
        prepare = self.done.replace("stage=6", "stage=1")
        stages = self.replay(DISPLAY, prepare.replace("arm_done=1", "arm_done=0"),
                             prepare, self.done, capture=[self.end])
        self.assertEqual(stages, ["ready", "journal-1", "core-1", "journal-armed",
                                  "journal-6", "core-6", "first", "after"])
        self.assertIn("display_before", t.load(self.out, "journal-1"))
        self.assertNotIn("display_before", t.load(self.out, "journal-6"))

    def test_previous_clean_terminal(self):
        self.start = self.end
        stages = self.replay(self.done.replace("fault=0", "fault=1"),
                             self.failed.replace("seq=1", "seq=2"))
        self.assertEqual(stages, ["ready", "journal-8", "core-8"])

    def test_only_one_bit_may_change(self):
        for row in [DISPLAY.replace("fault=1", "fault="+x) for x in ("2", "3", "4", "5", "7", "11")] + [
                DISPLAY.replace("open=1", "open=0"), DISPLAY.replace("poison=0", "poison=4"),
                DISPLAY.replace("undo=0", "undo=4"), DISPLAY.replace("veto=0", "veto=20"),
                DISPLAY.replace("ufs_step=0", "ufs_step=18"), DISPLAY.replace("stage=0", "stage=7"),
                DISPLAY.replace(EPOCH, "12"), DISPLAY+" fault=1", DISPLAY+" extra=0",
                self.failed.replace("seq=1", "seq=2"), self.failed.replace(EPOCH, "99"),
                self.failed.replace(" epoch="+EPOCH, ""), self.failed+" epoch="+EPOCH]:
            with self.subTest(row=row):
                self.assertEqual(self.replay(DISPLAY, row), ["ready", "unexpected"])
                self.assertEqual(t.load(self.out, "unexpected")["raw"][t.JOURNAL], row)

    def test_display_wait_does_not_restart_after_entry(self):
        for row in (INITIAL, DISPLAY, self.done.replace("stage=6", "stage=1")):
            self.assertEqual(self.replay(self.done.replace("stage=6", "stage=2"), row)[-1],
                             "unexpected")

    def test_initial_identity_and_fault_stay_strict(self):
        with self.assertRaises(ValueError):
            self.replay(initial=DISPLAY)
        with self.assertRaises(ValueError):
            self.replay(identity=(self.boot[0], "f"*64))
        for row in (DISPLAY, INITIAL.replace(EPOCH, "0"), INITIAL.replace(EPOCH, str(1 << 64)),
                    INITIAL.replace("guard=1", "guard=0")):
            self.start["raw"][t.JOURNAL] = row
            with self.assertRaises(ValueError):
                self.replay()
        self.assertFalse((self.out/"ready.json").exists())

    def test_full_snapshot_identity_and_epoch(self):
        for invalid in (dict(self.end, session="9"*64),
                        dict(self.end, raw=dict(self.end["raw"], lpm_journal=self.done.replace(EPOCH, "12")))):
            self.assertEqual(self.replay(DISPLAY, self.done, capture=[invalid])[-1], "unexpected")
            self.assertFalse((self.out/"after.json").exists())

    def test_old_protocol_keeps_exact_comparison(self):
        old = INITIAL.replace(" epoch="+EPOCH, "")
        self.start["raw"][t.JOURNAL] = old
        self.assertEqual(self.replay(old.replace("fault=0", "fault=1")), ["ready", "unexpected"])

    def test_offline_epoch_and_real_fault_still_block_completion(self):
        t.save(self.out, "before", self.start)
        for key in ("intent", "request"):
            t.save(self.out, key, t.record(self.start, trial=300015))
        t.save(self.out, "return", t.record(self.start, rc=0))
        t.save(self.out, "after", self.end)
        self.assertEqual(t.recover(self.out)["status"], "complete")
        for row in (self.done.replace(EPOCH, "12"), self.done.replace(" epoch="+EPOCH, ""),
                    self.done.replace("fault=0", "fault=1"), self.failed):
            t.save(self.out, "after", dict(self.end, raw=dict(self.end["raw"], lpm_journal=row)))
            self.assertEqual(t.recover(self.out)["status"], "insufficient")

    def test_persistent_fault_uses_original_deadline(self):
        with patch.object(t.time, "monotonic", side_effect=[0, 1, 124, 125]), \
             patch.object(t, "ctl", side_effect=["15", DISPLAY]):
            self.assertEqual(self.replay(DISPLAY, DISPLAY), ["ready", "timeout"])
        row = t.load(self.out, "timeout")
        self.assertEqual(row["display_before"]["journal"], DISPLAY)
        self.assertEqual(row["journal"], DISPLAY)
        self.assertEqual(row["pending"], "15")

    def test_intermediate_live_fault_cannot_disappear(self):
        stage = self.done.replace("stage=6", "stage=4")
        bad = stage.replace("fault=0", "fault=4")
        stages = self.replay(stage, *([bad]*10), self.failed)
        self.assertEqual(stages.count("journal-fault"), 1)
        self.assertEqual(stages[-2:], ["journal-8", "core-8"])
        self.assertEqual(t.load(self.out, "journal-fault")["raw"][t.JOURNAL], bad)

    def save_trial(self, depth=3):
        after, before = samples(depth, cohort=True)
        before["raw"][t.JOURNAL] = INITIAL+" ahb_before=0 ahb_resume=0 ahb_checks=0"
        fields = dict.fromkeys(t.UFS_FIRST, 0)
        fields.update(ufs_mode=2, ufs_park=int(not depth), ufs_unpark=int(not depth),
                      ufs_exits=int(bool(depth)), ufs_state=0x11ff7f7f if depth else 0,
                      ahb_before=3 if depth else 0, ahb_resume=0x80000003 if depth else 0,
                      ahb_checks=3 if depth else 0, epoch=EPOCH)
        after["raw"][t.JOURNAL] += "".join(f" {k}={v}" for k, v in fields.items())
        t.save(self.out, "before", before)
        for key in ("intent", "request"):
            t.save(self.out, key, t.record(before, trial=depth*100000+15))
        t.save(self.out, "return", t.record(before, rc=0))
        t.save(self.out, "after", after)
        self.assertEqual(t.recover(self.out)["status"], "complete")
        return after, before

    def test_clean_legacy_and_pl383_wfi(self):
        a, b = self.save_trial(0)
        a["raw"][t.JOURNAL] = a["raw"][t.JOURNAL].replace("ahb_checks=0", "ahb_checks=1")
        t.save(self.out, "after", a)
        self.assertEqual(t.recover(self.out)["status"], "insufficient")

    def test_strict_ufs_fields_and_masks(self):
        a, _ = self.save_trial()
        fields = t.r.fields(a["raw"][t.JOURNAL])
        for key, val in [("ufs_park", -1), ("ufs_unpark", -7), ("ufs_exits", 0),
                         ("ufs_mode", 1), ("ufs_exits", 2), ("ahb_before", 0xffffffff),
                         ("ahb_resume", 0xffffffff), ("ahb_resume", 2), ("ahb_checks", 2),
                         ("ahb_checks", 0), ("ufs_state", 0x11ffffff), ("ufs_state", 0x11ff7e7f),
                         ("ufs_state", 0x11ff1f1f), ("ufs_state", 0x01ff7f7f),
                         *[(k, 1) for k in t.UFS_FIRST],
                         *[("ufs_state", 0x11ff7f7f ^ (1 << i)) for i in
                           (*range(16, 28), 30, 31, 32)]]:
            with self.subTest(key=key, val=val), self.assertRaises(ValueError):
                t.verify_pl383_ufs(dict(fields, **{key: str(val)}), t.r.header(a)[3])
        for keys in [*[(k,) for k in t.AHB], t.AHB, ("ufs_step",), ("ufs_unpark",)]:
            with self.subTest(keys=keys):
                text = " ".join(f"{k}={v}" for k, v in fields.items() if k not in keys)
                t.save(self.out, "after", dict(a, raw=dict(a["raw"], lpm_journal=text)))
                self.assertEqual(t.recover(self.out)["status"], "insufficient")

    def test_non_hwcg_requires_running_branch(self):
        a, _ = self.save_trial()
        j = dict(t.r.fields(a["raw"][t.JOURNAL]), ahb_before="1", ahb_resume="1",
                 ahb_checks="0", ufs_state=str(0x01ff7f7f))
        c = t.r.header(a)[3]
        t.verify_pl383_ufs(j, c)
        for v in (0x80000001, 0xa0000001):
            with self.assertRaises(ValueError):
                t.verify_pl383_ufs(dict(j, ahb_resume=str(v)), c)
        t.verify_pl383_ufs(dict(j, ahb_resume=str(0xa0000001), ufs_state=str(0x21ff7f7f)), c)

    def test_faulted_intermediate_and_first_snapshots_block_complete(self):
        a, b = self.save_trial()
        for name, stage in (("first", 6), ("journal-armed", 1), ("journal-4", 4)):
            text = a["raw"][t.JOURNAL].replace("stage=6", f"stage={stage}")
            for fault in (1, 2, 4, 5):
                bad = text.replace("fault=0", f"fault={fault}")
                t.save(self.out, name, t.record(b, raw={t.JOURNAL: bad}))
                self.assertEqual(t.recover(self.out)["status"], "insufficient")
            bad = text.replace("ufs_step=0", "ufs_step=18")
            t.save(self.out, name, t.record(b, raw={t.JOURNAL: bad}))
            self.assertEqual(t.recover(self.out)["status"], "insufficient")
            t.save(self.out, name, t.record(b, raw={t.JOURNAL: text}))
            self.assertEqual(t.recover(self.out)["status"], "complete")
        t.save(self.out, "journal-fault", t.record(b))
        self.assertEqual(t.recover(self.out)["status"], "insufficient")


if __name__ == "__main__":
    unittest.main()
