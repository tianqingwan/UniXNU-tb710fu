# SPDX-License-Identifier: BSD-2-Clause-Patent
"""No device I/O, sleep or control writes. Exercise both sides of the wire offline."""
from contextlib import redirect_stdout, redirect_stderr
from io import StringIO
import json
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/"tools"), str(ROOT/"tests")]
import tb710fu_pl381_evidence as t
from test_tb710fu_pl378_once import samples, alter, UUID


def marker(stage=1, seq=1, epoch=42, prepare=1, **changes):
    fields = dict(epoch=epoch, seq=seq, prepare=prepare, stage=stage, steps=(1 << stage)-1,
                  requested=300015, arm_done=1, depth=3, veto=0, ready=3071, known=0,
                  awake=0, att=int(stage >= 4), pd=0, inl=int(stage >= 4), err=0, undo=0)
    fields.update(changes)
    return ("PL381 " + " ".join(f"{k}={v}" for k, v in fields.items()) + " end=381\n").encode()


class Evidence381(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.folder = Path(temporary.name)
        self.out = self.folder/"journal"
        self.cdc = self.folder/"wire"
        self.after, self.before = samples(cohort=True)
        for sample in (self.after, self.before):
            sample["raw"]["lpm_journal"] += " epoch=42"
            sample["missing"] = {}
        self.after["raw"]["lpm_journal"] += " dispatch=34 inline_at=288000012 reset_at=0 calls=1"

    def write(self, name, sample, field=None):
        with patch.object(t, "capture", return_value=sample):
            return t.save_endpoint(self.out, name, field)

    def pair(self):
        self.write("before", self.before)
        self.write("after", self.after)

    def feed(self, *parts, reason="stopped"):
        with self.cdc.open("xb") as f:
            rx = t.Receiver(f)
            for piece in parts:
                rx.feed(piece)
            rx.finish(reason)

    def test_paired_read_only(self):
        self.pair()
        self.feed(marker(), marker(2), marker(3), marker(4), marker(6))
        with patch.object(t.subprocess, "check_output", side_effect=AssertionError):
            result = t.recover(self.out, self.cdc)
        self.assertEqual(result["status"], "paired", result)
        self.assertEqual(result["pm"]["guest"], "psci_inline")
        self.assertFalse(result["pm"]["reset"])
        self.assertEqual(result["cdc"]["match"], "correlated")
        self.assertEqual(result["cdc"]["last_received"], "finished")
        self.assertEqual(result["pm"]["battery"]["change_pp"], -1)

    def test_record_never_replaced(self):
        self.pair()
        for name in ("before", "after"):
            with self.assertRaises((ValueError, FileExistsError)):
                self.write(name, self.before)

    def test_new_boot_empty_not_old_sleep(self):
        self.write("before", self.before)
        self.write("after", dict(self.before, session="c"*64))
        self.feed(marker(), marker(2), reason="io_error")
        result = t.recover(self.out, self.cdc)
        self.assertTrue(result["new_boot_empty"])
        self.assertEqual(result["status"], "new_boot")
        self.assertEqual(result["cdc"]["match"], "candidate")
        self.assertEqual(result["cdc"]["transport"], "io_error")
        self.assertNotIn("pm", result)

    def test_quiet_port_does_not_prove_reset(self):
        self.write("before", self.before)
        self.feed(b"not a journal\n", reason="timeout")
        result = t.recover(self.out, self.cdc)
        self.assertEqual(result["status"], "missing_after")
        self.assertNotIn("pm", result)
        self.assertEqual(result["cdc"]["match"], "none")
        self.assertEqual(result["cdc"]["transport"], "timeout")

    def test_separate_boot_and_epoch_checks(self):
        for key, value in [("epoch=42", "epoch=43"), (UUID, "BF7E4C1E-220A-40E1-B207-A5415CDCDD7E")]:
            result = t.interpret(self.before, alter(self.after, [(key, value)]))
            self.assertEqual(result["status"], "identity_conflict")
        self.assertEqual(t.interpret(self.before, self.before)["status"], "unchanged")
        b = alter(self.after, [("seq=1 ", "seq=2 ")])
        self.assertEqual(t.interpret(self.before, b)["status"], "nonadjacent")

    def test_cancel_and_open_is_read_time(self):
        a = alter(self.after, [("stage=6", "stage=7"), ("prepared=31", "prepared=30"),
                               ("veto=0", "veto=13")])
        result = t.interpret(self.before, a)
        self.assertEqual(result["status"], "cancelled")
        self.assertEqual((result["prepared"], result["open_at_read"]), (30, 1))
        self.assertNotIn("pm", result)

    def test_partial_fault_and_conflicting_journal(self):
        for old, new, status in [("stage=6", "stage=8", "recovery_fault"),
                                 ("fault=0", "fault=4", "recovery_fault"),
                                 ("stage=6", "stage=2", "incomplete"),
                                 ("veto=0", "veto=20", "vetoed"),
                                 ("steps=63", "steps=31", "incomplete"),
                                 ("returned=288000015", "returned=15", "incomplete"),
                                 ("irq_bits=2", "irq_bits=6", "incomplete")]:
            with self.subTest(new):
                a = alter(self.after, [(old, new)])
                self.assertEqual(t.interpret(self.before, a)["status"], status)

    def test_dispatch_and_return_fences(self):
        for change in (("dispatch=34", "dispatch=0"), ("dispatch=34", "dispatch=32"),
                       ("inline_at=288000012", "inline_at=0"), ("calls=1", "calls=2"),
                       ("inline_at=288000012", "inline_at=288000016"), ("reset_at=0", "reset_at=35")):
            with self.subTest(change):
                result = t.interpret(self.before, alter(self.after, [change]))
                self.assertEqual(result["status"], "incomplete")
                self.assertIsNone(result["pm"]["reset"])
        self.assertEqual(t.interpret(self.before, self.after)["boundaries"]["calls"], 1)

    def test_wfi_never_dispatches(self):
        a, b = samples(0, cohort=True)
        for sample in (a, b):
            sample["raw"]["lpm_journal"] += " epoch=42 dispatch=0 inline_at=0 reset_at=0 calls=0"
        self.assertEqual(t.interpret(b, a)["status"], "paired")
        self.assertEqual(t.interpret(b, alter(a, [("dispatch=0", "dispatch=35")]))["status"], "incomplete")

    def test_heartbeat_repeated_stage_and_split_lines(self):
        wire = marker(arm_done=0)+marker()+marker(2)
        self.feed(b"private console bytes\n", *[wire[i:i+1] for i in range(len(wire))])
        self.assertNotIn(b"private", self.cdc.read_bytes())
        report = t.read_stream(self.cdc, 42, 1, 1)
        self.assertEqual([e["stage"] for e in report["events"]], [1, 1, 2])
        self.assertFalse(report["issues"])

    def test_duplicate_field_and_missing_suffix(self):
        row = marker().strip()
        for invalid in (row[:-1], row.replace(b"inl=0", b"pd=0"), row.replace(b"known=0", b"known=10"),
                        row.replace(b"seq=1", b"seq=0"), row.replace(b"stage=1", b"stage=0"),
                        row.replace(b"undo=0", b"undo=0 undo=0"), row.replace(b"att=0", b"att=-1"),
                        row.replace(b"epoch=42", b"epoch=18446744073709551616"),
                        b"junk "+row, row+b" echo"):
            with self.assertRaises(ValueError):
                t.parse_marker(invalid)

    def test_truncated_duplicate_and_oversized_lines(self):
        self.feed(b"PL381 "+b"a"*1500, marker(), marker(2).replace(b"\n", b"\r\n"),
                  marker()[:-6]+b"\n", marker(3)[:32])
        report = t.read_stream(self.cdc, 42, 1)
        self.assertEqual(report["last_received"], "entry")
        self.assertIn("bad_frame", report["issues"])
        self.assertIn("short_frame", report["issues"])

    def test_epoch_sequence_and_prepare(self):
        self.feed(marker(seq=2), marker(epoch=10), marker(2, prepare=2))
        self.assertEqual(t.read_stream(self.cdc, 42, 1, 1)["match"], "conflict")
        self.assertEqual(t.read_stream(self.cdc, 42, 3)["match"], "none")
        self.assertEqual(len(t.read_stream(self.cdc, 42, 1)["events"]), 1)

    def test_same_identity_with_two_prepares(self):
        self.feed(marker(), marker(2, prepare=3))
        self.assertEqual(t.read_stream(self.cdc, 42, 1)["match"], "conflict")

    def test_out_of_order(self):
        self.feed(marker(2), marker(1))
        self.assertEqual(t.read_stream(self.cdc, 42, 1)["match"], "conflict")

    def test_torn_stream_tail(self):
        self.feed(marker(), marker(2))
        self.cdc.write_bytes(self.cdc.read_bytes()[:-8])
        report = t.read_stream(self.cdc, 42, 1)
        self.assertEqual(report["last_received"], "entry")
        self.assertIn("torn_tail", report["issues"])
        self.assertEqual(report["transport"], "unknown")

    def test_bad_stream_checksum(self):
        self.feed(marker(), marker(2))
        self.cdc.write_bytes(self.cdc.read_bytes().replace(b'"stage":2', b'"stage":3'))
        report = t.read_stream(self.cdc, 42, 1)
        self.assertEqual(report["last_received"], "prepare")
        self.assertIn("corrupt_stream", report["issues"])

    def test_after_reservation_and_bad_hash(self):
        self.write("before", self.before)
        (self.out/"after.reserved").touch()
        self.assertEqual(t.recover(self.out)["status"], "interrupted_after")
        a = self.out/"before.json"
        a.write_bytes(a.read_bytes().replace(b"epoch=42", b"epoch=22"))
        with self.assertRaisesRegex(ValueError, "checksum"):
            t.recover(self.out)

    def test_mixed_run(self):
        self.pair()
        a = t.load(self.out, "after")
        a["run"] = "0"*32
        t.once.save(self.out, "after", t.seal(a))
        with self.assertRaisesRegex(ValueError, "different run"):
            t.recover(self.out)

    def test_import(self):
        src = self.folder/"serial.txt"
        src.write_bytes(b"unrelated\n"+marker())
        with redirect_stdout(StringIO()), redirect_stderr(StringIO()):
            args = ["listen", "--file", str(self.cdc), "--input", str(src)]
            self.assertEqual(t.main(args), 0)
            self.assertEqual(t.main(args), 2)
        self.assertEqual(t.read_stream(self.cdc, 42, 1)["transport"], "eof")

    def test_unplug_has_no_automatic_reopen_or_writes(self):
        stream = Mock(in_waiting=32)
        stream.__enter__ = Mock(return_value=stream)
        stream.__exit__ = Mock(return_value=False)
        stream.read.side_effect = (marker(), OSError("unplugged"))
        serial = types.SimpleNamespace(Serial=Mock(return_value=stream))
        with patch.dict(sys.modules, serial=serial), self.assertRaises(OSError):
            t.record_stream(self.cdc, port="fake")
        stream.write.assert_not_called()
        stream.open.assert_called_once()
        report = t.read_stream(self.cdc, 42, 1)
        self.assertEqual(report["transport"], "io_error")
        self.assertEqual(report["last_received"], "prepare")

    def test_optional_interval_belongs_to_both_samples(self):
        self.before["field"] = {"marker": 1}
        self.after["field"] = {"marker": 2}
        self.write("before", self.before, self.folder)
        with patch.object(t, "field_command", return_value={"type": "battery-interval",
                                                           "kernel": UUID, "seconds": 25}):
            self.write("after", self.after, self.folder)
        self.assertEqual(t.recover(self.out)["whole_interval"]["seconds"], 25)
        power = t.load(self.out, "interval")
        power["end"] = "f"*64
        t.once.save(self.out, "interval", t.seal(power))
        with self.assertRaisesRegex(ValueError, "stale interval"):
            t.recover(self.out)

    def test_wireless_generation_and_restore(self):
        before = dict(wifi_sleep_status="v=1 gen=4 online=1")
        text = ("v=1 gen=6 online=1 request=5 ack=5 timeout=0 mode=2 phase=4 steps=1023"
                " park=0 restore=0 fatal=0")
        report = lambda sample: t.wifi_evidence(before, dict(wifi_sleep_status=sample))
        self.assertTrue(report(text)["endpoint_cycle"])
        self.assertIsNone(report(text.replace("mode=2", "mode=0"))["endpoint_cycle"])
        for change in (("phase=4", "phase=3"), ("steps=1023", "steps=31"),
                       ("ack=5", "ack=3"), ("restore=0", "restore=-5"), ("fatal=0", "fatal=1"),
                       ("timeout=0", "timeout=5")):
            self.assertFalse(report(text.replace(*change))["endpoint_cycle"])
        with self.assertRaises(ValueError):
            report(text.replace("gen=6", "gen=8"))

    def test_vote_endpoints_and_lost_updates(self):
        prefix = "version=1 seq=0 dropped=0 overflow=0 overlap=0 orphan=0 phase_miss=0"
        post = ("version=1 seq=1 dropped=1 overflow=0 overlap=0 orphan=0 phase_miss=0 "
                "pre=4 post=7 prepare=1 complete=1 armed=1 veto=0 undo=0 n=3 active=1 template=2 "
                "shared_mask=2 weak_mask=4 unknown_vcd=0 split=0 commit_s=a commit_w=3")
        def report(votes):
            return t.rpmh_evidence(dict(rpmh_trace=prefix), dict(rpmh_trace=post, rpmh_votes=votes),
                                   1, dict(veto="0", undo="0"))
        sample = "version=1 seq=1 pre=4 post=7"
        self.assertEqual(report(sample)["diagnostic_delta"]["dropped"], 1)
        self.assertEqual(report(sample)["commit_s"], 10)
        with self.assertRaises(ValueError):
            report(sample.replace("post=7", "post=8"))

    def test_endpoint_fences(self):
        with (patch.object(t.pm, "capture", return_value=self.before),
              patch.object(t.pm, "identity", return_value=(UUID, self.before["session"])),
              patch.object(t.once, "ctl", return_value="not the original cycle")):
            with self.assertRaisesRegex(ValueError, "cycle or boot changed"):
                t.capture()


if __name__ == "__main__":
    unittest.main()
