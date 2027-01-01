# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Offline fixtures for PMRD attribution, order controls and the read-only collector."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/"tools"))
import tb710fu_pl386_prepare as p


def line(t, text):
    return "2027-01-01 00:00:00.%03d Df powerd[118:0] %s" % (t, text)


will = line(0, p.POWER[0]+". UUID: 981E21B1-708C-48A4-872B-291890B4D8F2")
release = line(301, 'Process apsd.146 Released InteractivePushServiceTask '
                    '"com.apple.apsd-login" age:00:00:10  id:123')
root = [line(50, "PMRD: assertionsUser 0x48->0x49"),
        line(80, "PMRD: System sleep prevented by kPMCPUAssertion"),
        line(220, "PMRD: assertionsUser 0x49->0x41"),
        line(300, "PMRD: assertionsUser 0x41->0x40"),
        line(301, "PMRD: === START (ON_STATE->SLEEP_STATE, 9->0, 0x40c2) gen 2"),
        line(451, "PMRD: assertionsUser 0x40->0x41")]
wall = dict(utc_offset="-0800", will_sleep_utc_ns=p.base.utc("2027-01-01 00:00:00", "-0800"),
            priority_bounds_ms=[390, 440], client_max_ms_excluded_from_union={},
            intervals_ms=dict(linger_1=[50, 201], powerd_ack_0=[0, 50], powerd_ack_1=[302, 420]))


class Attribution(unittest.TestCase):
    def test_separate_release_from_ownership(self):
        d = p.attribute(wall, root, [will, release]*2, [will])
        self.assertFalse(d["missing"])
        self.assertEqual(d["cpu_duration_ms"], 250)
        self.assertEqual(d["clear_minus_linger_end_ms"], 99)
        self.assertEqual(d["clear_to_start_ms"], 1)
        self.assertEqual(len(d["apsd"]), 1)
        self.assertEqual(d["apsd"][0]["release_minus_clear_ms"], 1)
        self.assertIsNone(d["apsd"][0]["created_ms"])
        self.assertEqual(d["coverage"], dict(union_ms=418, duplicate_coverage_ms=151))

    def test_no_inference_from_early_ack_or_missing_edges(self):
        early = dict(wall, intervals_ms=dict(powerd_ack_1=[0, 40]))
        d = p.attribute(early, root[1:], [will], [will])
        self.assertIsNone(d["cpu_ms"])
        self.assertIsNone(d["transition_ack_ms"])
        self.assertIn("single_linger", d["missing"])
        self.assertIn("apsd_release", d["missing"])
        d = p.attribute(wall, root[:1]+root[2:], [release], [will])
        self.assertIn("cpu_prevention_in_window", d["missing"])
        self.assertFalse(d["apsd"])

    def test_wrong_uuid_ambiguous_pm_or_id(self):
        for pm, assertions in [(root, [will.replace("981E", "1234")]),
                               (root+[root[4].replace(".301", ".305")], [will]),
                               (root, [will, release, release.replace(".301", ".399")])]:
            with self.assertRaises(ValueError):
                p.attribute(wall, pm, assertions, [will])

    def test_late_acks_and_triple_coverage(self):
        self.assertEqual(p.windows([(0, 100), (10, 50), (20, 70)]),
                         dict(union_ms=100, duplicate_coverage_ms=90))
        d = p.attribute(dict(wall, intervals_ms=dict(powerd_ack_2=[303, 410],
                                                    powerd_ack_3=[310, 429])),
                        root, [will, release], [will])
        self.assertIsNone(d["transition_ack_ms"])

    def test_order_and_duplicate_cycle(self):
        def row(seq, mode, epoch):
            return dict(run=str((seq, epoch)), seq=seq, epoch=epoch, kernel="k", wifi=mode)

        a, b = row(1, 0, 1), row(2, 2, 1)
        with patch.object(p.base, "compare", side_effect=lambda *_: dict(exclusions=[], comparable=True)):
            d = p.compare([a, b])
            self.assertTrue(d["mode_order_confounded"])
            self.assertFalse(d["pairs"][0]["comparable"])
            self.assertFalse(p.compare([a, b, row(1, 2, 2)])["mode_order_confounded"])
        with self.assertRaises(ValueError):
            p.compare([a, dict(a, run="different")])

    def test_collect_fresh_directory_and_read_only_commands(self):
        class Log:
            stdout = "\n".join(root+[will, release])

        with tempfile.TemporaryDirectory() as tmp, patch.object(p.sys, "platform", "darwin"), \
             patch.object(p.base, "analyze", return_value={"kernel": "K"}), \
             patch.object(p.base.evidence.once, "load", return_value=dict(session="S", utc_ns=10**18)), \
             patch.object(p.base.evidence.pm, "identity", return_value=("K", "S")), \
             patch.object(p.subprocess, "run", return_value=Log()) as run:
            target = Path(tmp)/"slice"
            p.capture(Path(tmp), target)
            calls = [c.args[0] for c in run.call_args_list]
            self.assertEqual(calls[0][:2], ("/usr/bin/log", "show"))
            self.assertEqual(calls[1], ("/usr/bin/pmset", "-g", "log"))
            self.assertIn(release, (target/"assertions.txt").read_text())
            with self.assertRaises(ValueError):
                p.capture(Path(tmp), target)
            with patch.object(p.base.evidence.pm, "identity", return_value=("K", "wrong")):
                with self.assertRaises(ValueError):
                    p.capture(Path(tmp), Path(tmp)/"bad")
            self.assertEqual(run.call_count, 2)


if __name__ == "__main__":
    unittest.main()
