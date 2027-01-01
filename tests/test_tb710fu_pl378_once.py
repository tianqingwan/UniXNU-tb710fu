# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Host-only PL378 harness tests. No macOS tools or device connections."""
from argparse import Namespace
from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/"tools"), str(ROOT/"tests")]
from test_tb710fu_pl378_report import UUID, inputs, alter
import tb710fu_pl378_once as t


def samples(depth=3):
    a, b = inputs()
    if not depth:
        a = alter(a, [("depth=3", "depth=0"), ("wake=2", "wake=0"), ("psci_inline", "wfi"),
                      ("reason=1 intid=513", "reason=2 intid=27"), ("0x100c344", "0"),
                      ("attempts=1", "attempts=0"), ("inline_returns=1", "inline_returns=0"),
                      ("periodic=0 wfi=0", "periodic=1 wfi=140"), ("att=1", "att=0"),
                      ("inl=1", "inl=0"), ("final_irq=513 confirmed=2", "final_irq=4294967295 confirmed=0")])
    for item in a, b:
        item["run"] = "1"*32
        item["raw"]["lpm_trial"] = "0"
        item["raw"]["lpm_stats"] += " pmic=(rdy=1 att=0 st=0 key=533/0 alm=536/0/0 w=0) spi513=2 "
    b["raw"]["standby_status"] += " ready=1 phase=0 setup_err=0 off=0"
    common = " poison=0 fault=0 open=1 veto=0 undo=0"
    b["raw"][t.JOURNAL] = "seq=0 stage=0 requested=0" + common
    a["raw"][t.JOURNAL] = (
        f"seq=1 stage=6 steps={63 if depth else 59} requested={depth*100000+15} depth={depth}"
        f" wake={2 if depth else 0} prepare=1 entry=2 allowed={3 if depth else 0} returned=288000002"
        " restored=288000004 finished=288000005 cancel=0 window_ticks=288000000"
        f" att={int(bool(depth))} pd=0 inl={int(bool(depth))} err=0" + common)
    return a, b


class Once(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.out = Path(temp.name)
        self.a, self.b = samples()
        self.args = Namespace(depth=3, seconds=15, attended=True, kernel=UUID, out=self.out/"new")
        self.boot = UUID, self.b["session"]

    def save_pair(self, depth=3):
        a, b = samples(depth)
        t.save(self.out, "before", b)
        for name in ("intent", "request"):
            t.save(self.out, name, t.record(b, trial=depth*100000 + 15))
        t.save(self.out, "return", t.record(b, rc=0))
        t.save(self.out, "after", a)
        return a, b

    def test_offline_timer_and_rtc(self):
        with patch.object(t.sp, "run", side_effect=AssertionError):
            for depth in (0, 3):
                self.save_pair(depth)
                result = t.recover(self.out, UUID)
                self.assertEqual(result["status"], "complete", result)
                self.assertIs(result["report"]["rtc"], bool(depth))
                self.assertIs(result["report"]["reset"], False)  # E3 inline is not a reset
            self.assertIsNone(t.recover(self.out, "0"*36)["report"])

    def test_replay_rejects_stale_corrupt_missing_and_mixed(self):
        a, b = self.save_pair()
        for key in ("kernel", "session", "run"):
            t.save(self.out, "after", dict(a, **{key: "wrong"}))
            self.assertIsNone(t.recover(self.out)["report"])
        for old, new in (("seq=1 stage", "seq=2 stage"), ("steps=63", "steps=59"),
                         ("requested=300015", "requested=15"), ("pd=0", "pd=1"),
                         ("allowed=3", "allowed=1"), ("wake_s=15", "wake_s=16")):
            t.save(self.out, "after", alter(a, [(old, new)]))
            self.assertEqual(t.recover(self.out)["status"], "insufficient", old)
        (self.out/"after.json").write_text("{", encoding="utf8")
        self.assertIsNone(t.recover(self.out)["report"])
        (self.out/"after.json").unlink()
        t.save(self.out, "journal-6", t.record(b, raw={t.JOURNAL: a["raw"][t.JOURNAL]}))
        result = t.recover(self.out)
        self.assertIsNone(result["report"])
        self.assertEqual(result["last_observed_stage"], 6)

    def test_partial_capture_survives_report_or_display_failure(self):
        a, b = self.save_pair()
        (self.out/"after.json").unlink()
        first = True

        def read(key):
            nonlocal first
            if first:
                first = False
                return b["raw"][key]
            return a["raw"][key]

        def locked():
            self.assertTrue((self.out/"journal-6.json").exists())
            self.assertTrue((self.out/"core-6.json").exists())
            raise RuntimeError("simulated reboot before display driver responds")

        with patch.object(t.r, "identity", return_value=self.boot), patch.object(t.r, "capture", locked):
            with self.assertRaises(RuntimeError):
                t.observe(self.out, b, read)
        result = t.recover(self.out)
        self.assertEqual(result["source"], "core-6")
        self.assertEqual(result["status"], "insufficient")
        self.assertIs(result["report"]["reset"], False)

    def test_observer_saves_before_any_decode(self):
        reads = iter([self.b["raw"][t.JOURNAL], self.a["raw"][t.JOURNAL]])
        with patch.object(t.r, "identity", return_value=self.boot), \
             patch.object(t.r, "capture", return_value=self.a), \
             patch.object(t.r, "report", side_effect=AssertionError):
            t.observe(self.out, self.b,
                      lambda k: next(reads) if k == t.JOURNAL else self.a["raw"][k])
        self.assertEqual(t.load(self.out, "after")["raw"], self.a["raw"])

    def test_timeout_reads_pending_without_disarm(self):
        b = self.b
        with patch.object(t.r, "identity", return_value=self.boot), \
             patch.object(t.time, "monotonic", side_effect=[0, 126]), \
             patch.object(t, "ctl", side_effect=["15", "seq=0 stage=0"]), \
             patch.object(t.sp, "run", side_effect=AssertionError):
            t.observe(self.out, b, lambda k: b["raw"][k])
        self.assertEqual(t.load(self.out, "timeout")["pending"], "15")

    def test_first_snapshot_precedes_poweredon(self):
        self.save_pair()
        early = alter(self.a, [("powered=1", "powered=0"), ("ms=15000 cdc", "ms=0 cdc")])
        reads = iter([self.b["raw"][t.JOURNAL], self.a["raw"][t.JOURNAL], self.a["raw"][t.JOURNAL]])
        with patch.object(t.r, "identity", return_value=self.boot), \
             patch.object(t.r, "capture", side_effect=[early, self.a]), patch.object(t.time, "sleep"):
            t.observe(self.out, self.b,
                      lambda k: next(reads) if k == t.JOURNAL else self.a["raw"][k])
        self.assertEqual(t.load(self.out, "first")["raw"], early["raw"])
        self.assertEqual(t.recover(self.out)["status"], "complete")
        t.save(self.out, "after", dict(self.a, session="9"*64))
        result = t.recover(self.out)
        self.assertEqual(result["status"], "insufficient")
        self.assertEqual(result["source"], "first")
        self.assertIn("after", result["rejected"])

    def test_veto_keeps_fallback_observations(self):
        self.save_pair()
        a = alter(self.a, [("depth=3", "depth=0"), ("wake_s=15", "wake_s=2"), ("veto=0", "veto=12")])
        t.save(self.out, "after", a)
        result = t.recover(self.out)
        self.assertEqual(result["status"], "insufficient")
        self.assertEqual(result["report"]["depth"], 0)
        self.assertEqual(result["report"]["veto"], "display")

    def test_nonzero_wfi_baseline_and_faults(self):
        self.assertEqual(t.baseline(samples(0)[0], UUID)[-1], 1)
        for old, new in (("pct=95", "pct=5"), ("source=battery", "source=ac"),
                         ("phase=0", "phase=2"), ("open=1", "open=0"), ("fault=0", "fault=1"),
                         ("poison=0", "poison=2"), ("spi513=2", "spi513=3")):
            with self.assertRaises(ValueError, msg=old):
                t.baseline(alter(self.b, [(old, new)]), UUID)

    def test_legacy_controls_before_and_after_arm(self):
        for pending in (0, 15, 300015):
            raw = dict(self.b["raw"], cover_closed="0", no_sleep="0", sleep_psci_raw="0",
                       sleep_wake_irq="1", sleep_depth=str(pending//100000 if pending else 3),
                       sleep_wake_after=str(pending%100000), lpm_trial=str(pending))
            with patch.object(t, "ctl", side_effect=raw.__getitem__), \
                 patch.object(t.r, "identity", return_value=self.boot), \
                 patch.object(t.r, "power", return_value=raw["power"]):
                t.recheck(self.b, pending)
                for key in ("cover_closed", "sleep_psci_raw", "lpm_trial"):
                    raw[key] = "1"
                    with self.assertRaises(ValueError):
                        t.recheck(self.b, pending)
                    raw[key] = "0"

    def test_no_retry_or_unconditional_disarm(self):
        commands = []
        p = Mock()
        p.poll.return_value = None

        def invoke(cmd, **kwargs):
            commands.append(cmd)
            if cmd[-1] == "sleepnow":
                raise subprocess.TimeoutExpired(cmd, 90)
        with patch.object(t, "local_console"), patch.object(t.r, "capture", return_value=self.b), \
             patch.object(t, "recheck"), patch.object(t, "start", return_value=p), \
             patch.object(t.sp, "run", invoke), redirect_stderr(StringIO()):
            with self.assertRaises(subprocess.TimeoutExpired):
                t.run(self.args)
            with self.assertRaises(FileExistsError):
                t.run(self.args)
        self.assertEqual(commands, [["/usr/bin/sudo", "-v"],
                        [*t.SUDO, "/usr/sbin/sysctl", "-w", "kern.tb710fu_lpm_trial=300015"],
                        [*t.SUDO, "/usr/bin/pmset", "sleepnow"]])

    def test_dead_observer_blocks_arm(self):
        with patch.object(t, "local_console"), patch.object(t.r, "capture", return_value=self.b), \
             patch.object(t, "recheck"), patch.object(t, "start", side_effect=ValueError), \
             patch.object(t.sp, "run") as cmd:
            with self.assertRaises(ValueError):
                t.run(self.args)
        cmd.assert_called_once_with(["/usr/bin/sudo", "-v"], check=True, timeout=120)
        self.assertTrue((self.args.out/"abort.json").exists())

    def test_missing_attendance_or_unsupported_mode_never_reaches_live(self):
        for args in ([], ["--attended", "--seconds", "16"], ["--attended", "--depth", "2"]):
            with redirect_stderr(StringIO()), self.assertRaises(SystemExit), \
                 patch.object(t, "local_console", side_effect=AssertionError):
                t.main(["run", "--kernel", UUID, "--out", "new", "--depth", "3",
                        "--seconds", "15"] + args)

    def test_local_console_allows_launchd_key_agent_but_not_ssh_login(self):
        with patch.object(t.sys, "platform", "darwin"), patch.object(t.os, "getuid", return_value=501, create=True), \
             patch.object(t.os, "geteuid", return_value=501, create=True), \
             patch.object(t.os, "stat", return_value=Namespace(st_uid=501)), \
             patch.object(t.sys.stdin, "isatty", return_value=True), \
             patch.dict(t.os.environ, {"SSH_AUTH_SOCK": "agent.socket"}, clear=True):
            t.local_console()
            t.os.environ["SSH_CONNECTION"] = "remote"
            with self.assertRaises(ValueError):
                t.local_console()


if __name__ == "__main__":
    unittest.main()
