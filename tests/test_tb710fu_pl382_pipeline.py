# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Replay a real failed masked restore through the USB parser without a disk."""
from pathlib import Path
import runpy
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import tb710fu_pl382_evidence as pc

base = runpy.run_path(str(ROOT / "tests/test_tb710fu_lpm377.py"))
FAILURE = r"""
extern "C" void tb710fu_cdc_log_tap_append(const char *line, size_t n) {
    assert(n && n <= 808 && fwrite(line, 1, n, stdout) == n);
}
int main() {
    init();
    linkStuck=true;
    tb710fu_lpm_before_sleep();
    tb710fu_lpm_enter_masked();
    assert(tb710fu_lpm_entry_ok());
    tb710fu_lpm_boundary(1);
    tb710fu_lpm_boundary(2);
    ++armcpu_sleep_deep[1];
    ++armcpu_sleep_deep[3];
    tb710fu_lpm_exit_masked();
    journalCheck("stage=8 ");
    journalCheck("undo=4 ");
    journalCheck("ufs_exits=3 ");
    // No complete hook, userspace sample or APFS write after this point.
}
"""


class Board(base["Lpm"]):
    def test_lpm(self):
        text = self.run_mock(base["PRELUDE"], base["DRIVER"].split("int main(){")[0]+FAILURE)
        raw = text.encode()
        marker = pc.base.parse_marker(next(s for s in raw.splitlines() if s.startswith(b"PL381 ")))
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp)/"ring.bin"
            dst = Path(tmp)/"events.jsonl"
            src.write_bytes(raw)
            pc.record_stream(dst, source=src)
            report = pc.read_stream(dst, marker["epoch"], marker["seq"], marker["prepare"])
        self.assertEqual(report["match"], "correlated")
        self.assertEqual(report["issues"], [])
        self.assertEqual(report["missing_extensions"], [])
        self.assertEqual([e["stage"] for e in report["events"]], [1,1,2,3,4,8])
        self.assertEqual(report["last_received"], "restore_failed")
        self.assertEqual(report["returned"]["calls"], 1)
        self.assertGreater(report["returned"]["inline_at"], report["returned"]["dispatch"])
        self.assertEqual(report["returned"]["reset_at"], 0)
        self.assertEqual(len(report["returned"]["domains"]), 5)
        u, = report["ufs"]
        self.assertTrue(u["link_undo"])
        self.assertEqual((u["first_failure"], u["reg"], u["value"], u["exits"], u["unpark"]),
                         ("uic_result", 0x98, 1, 3, -3))


if __name__ == "__main__":
    unittest.main()
