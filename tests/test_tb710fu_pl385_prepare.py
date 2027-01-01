# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Synthetic two-clock PM transactions. No device, serial or power commands."""
from pathlib import Path
import json
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"tools"))
import tb710fu_pl385_prepare as p


def text(**values):
    return " ".join(f"{k}={v}" for k, v in values.items())


def sample():
    j = dict(seq=1, epoch=11, stage=6, steps=63, requested=300015, depth=3,
             wake=2, irq_bits=2, veto=0, undo=0, poison=0, fault=0, window_ticks=1700000,
             att=1, pd=0, inl=1, err=0, calls=1, arm_done=1, armed_rc=0, rtc_start=12,
             rtc_goal=27, failed_at=0, cancel=0, priority_hook=1, reset_at=0)
    j.update({k: v*19200 for k, v in dict(prepare=101, maps_at=102, rtc_at=103,
              armed_at=104, handoff_at=105, priority_at=905, masked_at=911, entry=912,
              allowed=913, dispatch=914, inline_at=1001, returned=1002, restored=1003,
              finished=1006).items()})
    ev = text(seq=1, status="resume", timing="ok", start_hz=p.HZ, end_hz=p.HZ,
              arm_hz=p.HZ, start=100*19200, end=1005*19200, arm_start=910*19200,
              arm_ticks=94*19200, pre_us=810000, arm_us=94000, post_us=1000, wake_after_s=15)
    pm = text(seq=1, status="resume", counter_hz=p.HZ, rpmh_hz=p.HZ, window_us=905000,
              attempts=1, powerdowns=0, inline_returns=1, errors=0, boot_path="psci_inline",
              fallback="none")
    c = dict(v=1, seq=1, depth=3, wake_s=15, veto=0, wake=2, undo=0, window_ticks=1700000,
             rpmh=1, ufs=2)
    return dict(sleep_evidence=ev, sleep_residency=pm, lpm_cycle=text(**c),
                lpm_journal=text(**j), wifi_sleep_status="mode=0 fatal=0 online=1", power="source=ac")


def logs():
    prefix = "2027-01-01 00:00:00"
    sleep = "Entering Sleep state due to 'Software Sleep pid=1'"
    summary = prefix+" -0800 Kernel Client Acks Delays to Sleep notifications: [powerd is slow(350 ms)]"
    linger = ' InternalPreventSleep "com.apple.powermanagement.darkwakelinger" id:10'
    return ([prefix+" -0800 Sleep "+sleep, summary, summary],
            [prefix+".100 Received kIOMessageSystemWillSleep",
             prefix+".200 Created"+linger, prefix+".700 TimedOut"+linger,
             prefix+".710 "+sleep],
            [prefix+".950 PM response took 350 ms (8, powerd)"])


class Timeline(unittest.TestCase):
    def setUp(self):
        self.raw = sample()
        self.j = p.fields(self.raw["lpm_journal"])
        self.c = p.fields(self.raw["lpm_cycle"])

    def analyze(self):
        return p.counter_report(self.raw, 1, self.j, self.c)

    def test_closure(self):
        row = self.analyze()
        self.assertEqual(sum(row["adjacent_ticks"].values()), 906*19200)
        self.assertEqual(row["ms"]["pre"], 810)
        self.assertEqual(row["ms"]["prepare_entry"], 811)
        self.assertEqual(row["ms"]["notify"], 800)
        self.assertEqual(row["ms"]["rtc_program"], 1)

    def test_optional_and_legacy(self):
        self.j.update(priority_hook="0", priority_at="0")
        self.assertNotIn("notify", self.analyze()["ms"])
        del self.j["maps_at"]
        with self.assertRaises(ValueError):
            self.analyze()
        for k in p.EXT:
            self.j.pop(k, None)
        self.assertNotIn("rtc_program", self.analyze()["ms"])

    def test_bad_clock_and_ownership(self):
        for key in ("maps_at", "handoff_at", "priority_hook", "rtc_goal", "calls", "finished"):
            original = self.j[key]
            self.j[key] = "0"
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.analyze()
            self.j[key] = original
        self.raw["sleep_evidence"] = self.raw["sleep_evidence"].replace("810000", "810001")
        with self.assertRaises(ValueError):
            self.analyze()

    def test_fallback(self):
        self.j.update(allowed="0", dispatch="0", inline_at="0", calls="0", att="0", veto="20",
                      inl="0", steps="59", fault="4")
        self.c["veto"] = "20"
        self.raw["sleep_residency"] = (self.raw["sleep_residency"].replace("attempts=1", "attempts=0")
            .replace("inline_returns=1", "inline_returns=0").replace("psci_inline", "wfi")
            .replace("none", "lpm_veto"))
        self.assertNotIn("entry_dispatch", self.analyze()["ms"])
        self.j["dispatch"] = "1"
        with self.assertRaises(ValueError):
            self.analyze()

    def test_log_pairing(self):
        base = p.utc("2027-01-01 00:00:00", "-0800")
        for key in ("id:11", "pid=2", "duplicate", "missing"):
            rows = logs()
            if key == "id:11":
                rows[1][2] = rows[1][2].replace("id:10", key)
            elif key == "pid=2":
                rows[1][-1] = rows[1][-1].replace("pid=1", key)
            elif key == "duplicate":
                rows[1].append(rows[1][0])
            else:
                rows[0].clear()
            with self.subTest(key=key), self.assertRaises(ValueError):
                p.wall_report(rows, base, base+p.SECOND, None, {})

    def test_capture(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)/"default"
            (folder/"observer").mkdir(parents=True)
            base = p.utc("2027-01-01 00:00:00", "-0800")
            ident = dict(kernel="11111111-1111-1111-1111-111111111111", session="f"*64)
            run = "a"*32

            def save(name, **data):
                (folder/(name+".json")).write_text(json.dumps(dict(**data)), encoding="utf8")

            def record(name, ms, **data):
                save(name, **ident, run=run, utc_ns=base+ms*p.MS, **data)

            old = dict(lpm_cycle="v=1 seq=0", lpm_journal="epoch=11 stage=0 seq=0 prepare=0",
                       power="source=ac")
            for name, raw in (("before", old), ("after", self.raw)):
                save(name, **p.evidence.seal(dict(schema=381, kind=name, run=run,
                                                  item=dict(**ident, raw=raw))))
            record("intent", 20, trial=300015, wifi=0)
            record("request", 50, trial=300015, wifi=0)
            record("return", 110, rc=0)
            record("observer/first", 1300, raw=self.raw)
            record("observer/journal-armed", 250, raw=dict(lpm_journal=text(**dict(self.j, stage=1))))
            self.assertIsNone(p.analyze(folder)["wall"])
            with self.assertRaises(ValueError):
                p.analyze(folder, True)
            for name, lines in zip(p.LOGS, logs()):
                (folder.parent/name).write_text("\n".join(lines), encoding="utf8")
            row = p.analyze(folder, True)
            wall = row["wall"]
            self.assertEqual((wall["union_ms"], wall["overlap_ms"]), (750, 100))
            self.assertEqual(wall["priority_bounds_ms"], [755, 951])
            self.assertEqual(wall["client_max_ms_excluded_from_union"]["Kernel"], {"powerd": 350})
            other = dict(row, run="b"*32)
            self.assertTrue(p.compare(row, other)["comparable"])
            self.assertFalse(p.compare(row, dict(other, fault=4))["comparable"])
            bad = (folder/"after.json")
            bad.write_text(bad.read_text().replace("epoch=11", "epoch=12"), encoding="utf8")
            with self.assertRaisesRegex(ValueError, "checksum"):
                p.analyze(folder)


if __name__ == "__main__":
    unittest.main()
