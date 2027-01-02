# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Synthetic PL388 receipts. Replay sealed pairs without a device or local captures."""
from pathlib import Path
import re
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "tests")]
import tb710fu_pl384_rpmh as legacy
import tb710fu_pl387_rpmh as extended
from test_tb710fu_pl386_rpmh import samples, run, replace


def trial(grade, cx=9, mx=8):
    count = (3, 4, 5, 7)[grade]
    mask = (1 << count) - 1
    pair = samples(rsc_en0=mask, rsc_en2=mask, rsc_wait2=mask)
    names = {"MC0": "50000:4700000:16:0", "SH0": "50004:4800000:64:1", "ACV": "50068:1:0:12",
             "xo.lvl": "300d0:0:0:256", "MM0": "50028:2350000:64:4",
             "cx.lvl": "30000:0:0:256", "mx.lvl": "30010:0:0:256"}
    for seq, item in enumerate(pair):
        raw = item["raw"]
        raw["lpm_cycle"] += (f" exp={grade*seq} exp_err=0 exp_applied={int(bool(seq and grade))}")
        level = grade * seq
        raw["lpm_cycle"] += (f" exp_xo={3 if level else 0} exp_mm={0x60080020 if level >= 2 else 0}"
                             f" exp_cx={cx if level == 3 else 0} exp_mx={mx if level == 3 else 0}")
        if level:
            raw["lpm_journal"] = replace(raw["lpm_journal"], required=4095, ready=4095, known=2,
                                         requested=300060, rtc_goal=70)
            raw["lpm_cycle"] = replace(raw["lpm_cycle"], wake_s=60)
            raw["sleep_evidence"] = replace(raw["sleep_evidence"], wake_after_s=60)
        # Reserve two earlier tickets for GPU and camera. The existing USB
        # batch has room for its XO request. CPU park and restore keep order.
        for key in ("rpmh_votes", "rpmh_trace", "rpmh_boot"):
            raw[key] = re.sub(r"\b(serial|pre|at|post)=([1-9]\d*)",
                              lambda m: m[1]+"="+str(int(m[2])+2), raw[key])
        votes = re.sub(r":([1-9]\d*)/", lambda m: ":"+str(int(m[1])+2)+"/", raw["rpmh_votes"])
        raw["rpmh_votes"] = votes.replace("usb:?:44500", "usb:xo.lvl:300d0").replace("/4b0/", "/3/")
        header = (f"version=1 seq={seq} serial={9 if seq else 5} dropped=0 overflow=0 "
                  "overlap=0 orphan=0 phase_miss=0 ")
        raw["rpmh_db"] = (header + "ready=1 db=142 corrupt=16 db_overflow=0 bounds=0 type=16 "
                          "alignment=0 aux=0 targets=16")
        for n, key in enumerate(extended.WATCH):
            data = "ok:"+names[key]+":1:1" if key in names else "missing:0:0:0:256:0:0"
            raw["rpmh_db"] += f" d{n}={key}:{data}"
        extra = header+f"rows=4 pre={7*seq} post={9*seq}"
        for n, (key, word) in enumerate((("cx.lvl", cx), ("mx.lvl", mx), ("mx.lvl", 5), ("MM0", 0x60080020))):
            src, ticket, ack = ("gpu", 1, "irq_cmd") if n < 2 else ("camera", 2, "irq_idle")
            checked = f"{ticket}/{word:x}"
            value = checked+"/"+ack
            cells = [value]*3+[checked]*3 if seq else ["-", "-", value, "-", "-", checked]
            extra += f" v{n}={src}:{key}:{names[key].split(':')[0]}:0:1:0:0:"+":".join(cells)
        raw["rpmh_extra"] = extra
    raw = pair[1]["raw"]
    raw["lpm_cycle"] = replace(raw["lpm_cycle"], votes=count)
    trace = replace(raw["rpmh_trace"], template=count, n=count, groups=3+int(grade >= 2),
                    weak_mask="d" if grade else "5")
    extra = ("xo.lvl:300d0:256:0:0:0:3", "MM0:50028:4:2350000:64:40000000:60080020",
             f"cx.lvl:30000:256:0:0:0:{cx:x}", f"mx.lvl:30010:256:0:0:0:{mx:x}")
    raw["rpmh_trace"] = trace+"".join(f" p{i}={p}:template" for i, p in enumerate(extra[:count-3], 3))
    return pair


class Replay(unittest.TestCase):
    def test_extended(self):
        for grade, count in enumerate((3, 4, 5, 7)):
            with self.subTest(grade=grade):
                pair = trial(grade)
                report = run(pair)
                self.assertEqual(report["status"], "verified", report)
                row, = report["rounds"]
                self.assertEqual((row["experiment"], len(row["plan"])), (grade, count))
                a, b = [item["raw"] for item in pair]
                targets = extended.compare(a, b, 1)["catalog"]["targets"]
                for name, expected in (("cx.lvl", 9), ("mx.lvl", 8)):
                    t = targets[name]
                    self.assertEqual(t["programmed_wake"], expected if grade == 3 else None)
                    self.assertIs(t["differs_from_checked"], False if grade == 3 else None)

    def test_wrong_commands_and_receipts(self):
        for key, old, new in (
            ("lpm_cycle", "exp=3", "exp=2"), ("lpm_cycle", "rpmh=1", "rpmh=3"),
            ("lpm_cycle", "exp_err=0", "exp_err=4"), ("lpm_cycle", "exp_applied=1", "exp_applied=0"),
            ("lpm_cycle", "exp_cx=9", "exp_cx=7"), ("lpm_journal", "known=2", "known=0"),
            ("lpm_journal", "required=4095", "required=3071"),
            ("rpmh_trace", "MC0:50000", "MC0:50040"), ("rpmh_trace", "xo.lvl:300d0", "xo.lvl:300c0"),
            ("rpmh_trace", "0:3:template", "0:2:template"), ("rpmh_trace", "60080020", "60080021"),
            ("rpmh_trace", "MM0:50028", "MM0:50024"), ("rpmh_trace", "cx.lvl:30000", "cx.lvl:30004"),
            ("rpmh_trace", "0:9:template", "0:7:template"), ("rpmh_trace", "0:8:template", "0:9:template"),
            ("rpmh_votes", "3/3/delay", "3/4/delay"), ("rpmh_extra", "1/9/irq_cmd", "1/8/irq_cmd"),
            ("lpm_journal", "rsc_a0=0 rsc_a1=0 rsc_a2=0 rsc_seen=0 rsc_clear=0",
             "rsc_a0=1 rsc_a1=0 rsc_a2=0 rsc_seen=0 rsc_clear=16"),
        ):
            with self.subTest(key=key, new=new):
                pair = trial(3)
                raw = pair[1]["raw"]
                self.assertIn(old, raw[key])
                raw[key] = raw[key].replace(old, new)
                self.assertEqual(run(pair)["status"], "incomplete")
        self.assertEqual(run(trial(3, mx=4))["status"], "incomplete")

    def test_receipt_must_match_even_when_cycle_and_trace_agree(self):
        for level, field, value, word, wrong in (
                (2, "exp_mm", 0x60080021, "60080020", "60080021"),
                (3, "exp_cx", 10, "0:9:template", "0:a:template")):
            pair = trial(level)
            raw = pair[1]["raw"]
            raw["lpm_cycle"] = replace(raw["lpm_cycle"], **{field: value})
            raw["rpmh_trace"] = raw["rpmh_trace"].replace(word, wrong)
            self.assertIn("WAKE disagrees", run(pair)["rounds"][0]["reason"])

    def test_legacy(self):
        self.assertEqual(run(samples())["status"], "verified")
        a, b = [item["raw"] for item in trial(1)]
        b["lpm_cycle"] = b["lpm_cycle"].split(" exp=")[0]
        report = legacy.describe(legacy.endpoint(a, 0), legacy.endpoint(b, 1), 1)
        self.assertIn("incomplete_ddr_plan", report["issues"])


if __name__ == "__main__":
    unittest.main()
