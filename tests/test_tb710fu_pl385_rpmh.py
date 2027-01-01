# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Sealed in-memory fixtures and optional read-only replay of three owner captures."""
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "tests")]
import tb710fu_pl385_rpmh as audit
from test_tb710fu_pl384_rpmh import endpoints, PLAN


def replace(line, **changes):
    return " ".join(k + "=" + str(changes.get(k, v)) for k, _, v in
                    (word.partition("=") for word in line.split()))


def fixture(id=1):
    before, after = endpoints()
    raw = after["raw"]
    for i, item in enumerate((before, after)):
        item["session"] = ("%064x" % id)
        item["raw"]["wifi_sleep_status"] = (
            f"v=1 gen={2*i} request={i} ack={i} timeout=0 online=1 mode=0 phase={4*i} "
            "park=0 restore=0 fatal=0 steps=0")
    raw["lpm_journal"] += " " + raw["lpm_cycle"].split("window_ticks=287999994 ")[1]
    for k in audit.SOC:
        raw["lpm_journal"] += f" {k}_valid=1 {k}_count=0 {k}_ticks=0"
    return before, after


def wifi_failure():
    pair = fixture()
    before, after = pair
    raw = after["raw"]
    raw["lpm_stats"] = before["raw"]["lpm_stats"]
    raw["sleep_residency"] = replace(raw["sleep_residency"], boot_path="wfi", fallback="lpm_veto",
                                     wfi=40, attempts=0, inline_returns=0, psci_state=0)
    raw["lpm_cycle"] = replace(raw["lpm_cycle"], ok=0, veto=20, votes=0, park=1, unpark=1,
                               wake=0, apss_count=0, apss_ticks=0)
    raw["lpm_journal"] = replace(raw["lpm_journal"], steps=59, allowed=0, att=0, inl=0, veto=20,
                                 ready=31, dispatch=0, inline_at=0, calls=0, fault=4, wake=0,
                                 apss_count=0, apss_ticks=0)
    raw["rpmh_trace"] = replace(raw["rpmh_trace"].replace(PLAN, ""), armed=0, veto=20, at=0, n=0,
                                template=0, shared_mask=0, weak_mask=0, normal_delta=0, groups=0,
                                max_group=0, bcm_sets=0)
    raw["wifi_sleep_status"] = replace(raw["wifi_sleep_status"], mode=2, online=0, phase=5,
                                       park=-5, restore=-5, fatal=1)
    return pair


def replay(*pairs, broken=False):
    def load(path, kind):
        idx = int(path.name)
        item = pairs[idx][int(kind == "after")]
        record = audit.evidence.seal(dict(schema=381, run="%032x" % (idx+1), kind=kind, item=item))
        if broken:
            record["data"]["run"] = "0" * 32
        return record
    with patch.object(audit.evidence.once, "load", side_effect=load):
        return audit.audit(map(str, range(len(pairs))))


class Replay(unittest.TestCase):
    def test_distinct_boots(self):
        report = replay(fixture(1), fixture(2))
        self.assertEqual(report["status"], "audited", report)
        group, = report["groups"]
        self.assertTrue(group["apss_positive_soc_flat_repeated"])
        self.assertEqual(group["templates"], 3)
        self.assertEqual(len(group["common_normal_mismatch"]), 5)
        self.assertEqual(group["common_usb_candidates"], [])
        item = report["rounds"][0]
        self.assertTrue(item["plan"][0]["normal"]["usb"]["historical"])
        self.assertIsNone(item["domains"]["masked"]["adsp"])
        for k in ("confirmed_blocker", "tcs_executed", "power_change", "merged_demand"):
            self.assertIsNone(report[k])

    def test_duplicate_or_tamper(self):
        report = replay(fixture(), fixture())
        self.assertEqual(report["status"], "incomplete")
        self.assertEqual(report["groups"][0]["indices"], [0])
        self.assertFalse(replay(fixture(), broken=True)["groups"])

    def test_active_not_pooled_with_template(self):
        second = fixture(2)
        raw = second[1]["raw"]
        raw["rpmh_trace"] = replace(raw["rpmh_trace"], template=2, active=1, active_mask=1).replace(
            "63fd4ff5:template", "600cc253:active")
        report = replay(fixture(), second)
        self.assertEqual([g["active"] for g in report["groups"]], [0, 1])
        self.assertFalse(report["rounds"][1]["plan"][0]["normal"]["usb"]["differs"])

    def test_older_usb_is_a_candidate_only(self):
        pair = fixture()
        for item in pair:
            raw = item["raw"]
            raw["rpmh_votes"] = raw["rpmh_votes"].replace("?:44500", "xo.lvl:300d0")
        report = replay(pair)
        self.assertEqual(report["groups"][0]["common_usb_candidates"], ["xo.lvl"])
        self.assertTrue(report["rounds"][0]["outside_arc_bcm"][0]["historical"])
        self.assertIsNone(report["confirmed_blocker"])

    def test_usb_same_label_different_address(self):
        pairs = fixture(1), fixture(2)
        for pair, address in zip(pairs, ("300d0", "300d4")):
            for item in pair:
                raw = item["raw"]
                raw["rpmh_votes"] = raw["rpmh_votes"].replace("?:44500", "xo.lvl:" + address)
        group, = replay(*pairs)["groups"]
        self.assertEqual(group["common_usb_candidates"], [])

    def test_mismatched_window_and_invalid_sample(self):
        for edits in (dict(ddr_ticks=78, ddr_count=1), dict(apss_ticks=17),
                      dict(ddr_valid=0, ddr_ticks=1), dict(cxsd_count=1), dict(ready=0)):
            pair = fixture()
            raw = pair[1]["raw"]
            raw["lpm_journal"] = replace(raw["lpm_journal"], **edits)
            self.assertFalse(replay(pair)["groups"], edits)

    def test_unknown_is_not_zero(self):
        pair = fixture()
        raw = pair[1]["raw"]
        raw["lpm_journal"] = replace(raw["lpm_journal"], ddr_valid=0)
        report = replay(fixture(2), pair)
        self.assertEqual(report["rounds"][1]["domains"]["pattern"], "unknown")
        self.assertFalse(report["groups"][0]["apss_positive_soc_flat_repeated"])

    def test_valid_soc_residency(self):
        pair = fixture()
        raw = pair[1]["raw"]
        raw["sleep_evidence"] = replace(raw["sleep_evidence"], ddr1="ok,1,1,19200001,19200000")
        raw["sleep_residency"] = replace(raw["sleep_residency"], ddr_count=1,
                                         ddr_ticks=19200000, ddr_ms=1000, ddr_bp=625)
        self.assertEqual(replay(pair)["rounds"][0]["domains"]["pattern"], "soc_change_only_in_wider_window")
        raw["lpm_journal"] = replace(raw["lpm_journal"], ddr_count=1, ddr_ticks=19200000)
        self.assertEqual(replay(pair)["rounds"][0]["domains"]["pattern"], "soc_residency")

    def test_wifi_exclusion(self):
        report = replay(fixture(2), wifi_failure())
        self.assertEqual(report["status"], "veto_present", report)
        self.assertEqual(report["groups"][0]["indices"], [0])
        veto = report["rounds"][1]
        self.assertFalse(veto["sleep_tcs_armed"])
        self.assertEqual(veto["sources_updated"], ["cpu", "park", "restore"])
        self.assertEqual(veto["pm_fault"], 4)
        self.assertEqual(veto["wifi"]["online"], 0)

    def test_veto_contradictions(self):
        for key, edits in (("lpm_cycle", dict(votes=1)), ("rpmh_trace", dict(at=5)),
                           ("lpm_journal", dict(dispatch=99)), ("wifi_sleep_status", dict(gen=4)),
                           ("sleep_residency", dict(attempts=1)), ("lpm_journal", dict(fault=0))):
            pair = wifi_failure()
            raw = pair[1]["raw"]
            raw[key] = replace(raw[key], **edits)
            self.assertEqual(replay(pair)["status"], "incomplete", key)

    @unittest.skipUnless(os.environ.get("PL385_CAPTURE_ROOT"), "local sealed captures not supplied")
    def test_local_captures(self):
        root = Path(os.environ["PL385_CAPTURE_ROOT"])
        pl383, pl384 = [next(root.glob("PL%d-开盖睡眠取证-*" % n)) for n in (383, 384)]
        report = audit.audit([pl383 / "default", pl384 / "default", pl384 / "wifi"])
        self.assertEqual(report["status"], "veto_present", report)
        group, = report["groups"]
        self.assertEqual(group["common_usb_candidates"], ["CN0", "SN2", "xo.lvl"])
        self.assertEqual(group["patterns"], {"apss_positive_soc_flat": 2})
        self.assertEqual([r["domains"]["masked"]["apss"]["ticks"] for r in report["rounds"]],
                         [84417209, 88963720, 0])
        self.assertEqual(report["rounds"][2]["wfi"], 40)


if __name__ == "__main__":
    unittest.main()
